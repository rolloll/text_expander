"""Windows 로그인 시 자동 실행 등록/해제.

HKEY_CURRENT_USER\\...\\Run 에 값을 쓰는 방식을 쓴다. 관리자 권한이 필요 없고(레지스트리의
이 위치는 현재 로그인 사용자 전용), 별도 설치 프로그램 없이도 동작한다.

레지스트리에 실제로 등록되어 있는지 여부를 그대로 진실의 원천으로 쓴다(별도로 settings.json에
on/off 상태를 중복 저장하지 않음) — 사용자가 Windows의 '시작 앱' 설정에서 직접 끈 경우에도
체크박스가 항상 실제 상태를 정확히 반영하게 하기 위해서다.
"""
import os
import sys
import winreg

_RUN_KEY_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
_VALUE_NAME = "TextExpander"


def _startup_command():
    """지금 실행 방식에 맞는 시작 명령 문자열을 만든다.

    PyInstaller로 빌드된 exe로 실행 중이면 그 exe 경로를 그대로 쓴다. 소스에서
    `python app.py`로 실행 중일 때는 콘솔 창이 뜨지 않는 pythonw.exe로 app.py를
    실행하는 명령을 만든다(같은 폴더의 run_silent.vbs와 동일한 방식).
    """
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    pythonw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if not os.path.exists(pythonw):
        pythonw = sys.executable  # 폴백: pythonw가 없으면 최소한 실행은 되게 함
    app_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.py")
    return f'"{pythonw}" "{app_path}"'


def is_enabled():
    """현재 로그인 시 자동 실행이 등록되어 있는지 확인."""
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY_PATH, 0, winreg.KEY_READ) as key:
            winreg.QueryValueEx(key, _VALUE_NAME)
        return True
    except FileNotFoundError:
        return False


def set_enabled(enabled):
    """자동 실행을 켜거나 끈다. 실패 시 OSError를 그대로 호출자에게 전파한다."""
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _RUN_KEY_PATH, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, _VALUE_NAME, 0, winreg.REG_SZ, _startup_command())
        else:
            try:
                winreg.DeleteValue(key, _VALUE_NAME)
            except FileNotFoundError:
                pass  # 이미 등록되어 있지 않음 — 목표 상태 달성
