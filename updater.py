"""GitHub 릴리스 기반 자동 업데이트: 새 버전 확인, 알림, 다운로드 후 자기 교체.

동작 개요
---------
1. 백그라운드 스레드에서 GitHub Releases API로 최신 태그를 확인한다. 네트워크 실패는
   예외를 절대 밖으로 내지 않고 조용히 무시한다 — 업데이트 확인은 부가 기능이라
   오프라인/방화벽/사내망 환경에서 앱 시작을 막거나 에러를 띄우면 안 된다.
2. 현재 실행 중인 버전보다 새 버전이면 호출자(app.py)가 사용자에게 알리고, 동의하면
   릴리스 zip을 받아 그 안의 exe를 추출한다.
3. 실행 중인 exe는 자기 자신을 덮어쓸 수 없다(Windows가 실행 중 파일을 잠근다).
   그래서 새 exe를 임시 파일로 받아둔 뒤, 별도 배치 스크립트를 하나 띄워 "이
   프로세스(PID)가 완전히 끝날 때까지 기다렸다가 → 옛 exe를 새 exe로 교체 →
   재실행"하게 시키고, 현재 프로세스는 스스로 종료해서 파일 잠금을 풀어준다.
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import urllib.request
import zipfile

REPO = "rolloll/Brevia"
API_LATEST_RELEASE = f"https://api.github.com/repos/{REPO}/releases/latest"
CHECK_TIMEOUT = 6   # 초 — 응답 없는 네트워크에 앱이 무한정 매달리지 않도록
DOWNLOAD_TIMEOUT = 30


def _parse_version(s):
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", s or "")
    return tuple(int(x) for x in m.groups()) if m else None


def is_newer(remote_tag, current_version):
    rv, cv = _parse_version(remote_tag), _parse_version(current_version)
    return rv is not None and cv is not None and rv > cv


def check_latest():
    """{"tag", "url"(zip 에셋), "notes"} 또는 실패 시 None. 절대 예외를 전파하지
    않는다 — 호출자는 이 결과가 곧 '지금은 새 버전 여부를 알 수 없음'일 수 있다고
    가정하고 조용히 넘어가야 한다."""
    try:
        req = urllib.request.Request(
            API_LATEST_RELEASE,
            headers={"Accept": "application/vnd.github+json", "User-Agent": "Brevia-updater"})
        with urllib.request.urlopen(req, timeout=CHECK_TIMEOUT) as resp:
            data = json.load(resp)
        tag = data.get("tag_name", "")
        zip_asset = next(
            (a for a in data.get("assets", []) if a.get("name", "").lower().endswith(".zip")), None)
        if not tag or not zip_asset:
            return None
        return {"tag": tag, "url": zip_asset["browser_download_url"], "notes": data.get("body") or ""}
    except Exception as e:
        print(f"[updater] 업데이트 확인 실패(무시하고 계속 진행): {e}")
        return None


def check_for_update_async(current_version, on_update_available):
    """백그라운드 스레드에서 확인하고, 새 버전이 있으면 on_update_available(info)를
    (그 백그라운드 스레드에서 그대로) 호출한다 — Tk 위젯을 건드려야 하는 콜백이면
    호출자가 반드시 root.after(0, ...)로 메인 스레드에 넘겨야 한다."""
    if not current_version:
        return  # 소스 실행 등으로 버전을 알 수 없으면 비교 자체가 불가능

    def run():
        info = check_latest()
        if info and is_newer(info["tag"], current_version):
            on_update_available(info)
    threading.Thread(target=run, daemon=True).start()


def download_and_apply(url):
    """새 버전 zip을 받아 exe를 추출하고, 교체+재시작 스크립트를 실행한다.

    반환: True면 교체 스크립트가 정상적으로 예약됨(호출자는 곧바로 앱을 종료해야
    한다). False면 (예: 소스 실행이라 교체할 단일 exe가 없어서) 아무 일도 일어나지
    않았다. 네트워크/zip 오류는 예외로 전파하므로 호출자가 사용자에게 알려야 한다.
    """
    if not getattr(sys, "frozen", False):
        print("[updater] 소스에서 실행 중이라 자동 업데이트(자기 교체)를 건너뜁니다.")
        return False

    current_exe = sys.executable
    tmp_dir = tempfile.mkdtemp(prefix="brevia_update_")
    zip_path = os.path.join(tmp_dir, "update.zip")

    req = urllib.request.Request(url, headers={"User-Agent": "Brevia-updater"})
    with urllib.request.urlopen(req, timeout=DOWNLOAD_TIMEOUT) as resp, open(zip_path, "wb") as f:
        while True:
            chunk = resp.read(65536)
            if not chunk:
                break
            f.write(chunk)

    with zipfile.ZipFile(zip_path) as zf:
        exe_name = next((n for n in zf.namelist() if n.lower().endswith(".exe")), None)
        if not exe_name:
            raise RuntimeError("릴리스 zip 안에서 실행 파일(.exe)을 찾지 못했습니다.")
        new_exe_path = os.path.join(tmp_dir, "Brevia.new.exe")
        with zf.open(exe_name) as src, open(new_exe_path, "wb") as dst:
            dst.write(src.read())

    _spawn_replace_script(current_exe, new_exe_path)
    return True


def _spawn_replace_script(current_exe, new_exe_path):
    """현재 프로세스가 완전히 종료돼야 exe 파일 잠금이 풀리므로, 별도 cmd.exe가 이
    PID가 사라질 때까지 기다렸다가 파일을 바꿔치고 재실행하도록 배치 스크립트를
    만들어 띄운다. 스크립트 자신은 마지막에 스스로를 지운다."""
    pid = os.getpid()
    bat_path = os.path.join(tempfile.gettempdir(), f"brevia_update_{pid}.bat")
    script = (
        "@echo off\r\n"
        ":wait\r\n"
        f'tasklist /FI "PID eq {pid}" | find "{pid}" >nul\r\n'
        "if not errorlevel 1 (\r\n"
        "    timeout /t 1 /nobreak >nul\r\n"
        "    goto wait\r\n"
        ")\r\n"
        f'move /y "{new_exe_path}" "{current_exe}" >nul\r\n'
        f'start "" "{current_exe}"\r\n'
        'del "%~f0"\r\n'
    )
    with open(bat_path, "w", encoding="mbcs") as f:
        f.write(script)
    subprocess.Popen(["cmd.exe", "/c", bat_path],
                      creationflags=subprocess.CREATE_NO_WINDOW, close_fds=True)
