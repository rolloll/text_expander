"""스니펫과 설정 저장/로드 (언어별 분리 저장).

파일 구성
---------
- settings.json          : 전역 설정 + 언어 목록
- snippets_<lang>.json   : 언어별 스니펫 ( {"snippets": [...]} )

예) snippets_ko.json, snippets_en.json

저장 위치
---------
항상 `C:\\Brevia`에 저장한다 — 실행 파일을 어느 폴더에 두든, GitHub에서 새로 받아
실행 파일 자체가 새 폴더에 있든 데이터 위치가 항상 동일하게 유지되도록 사용자가
명시적으로 요청한 방식이다. `C:\\Brevia`를 만들거나 쓸 수 없는 예외적인 경우(권한
정책이 막힌 환경 등)에만 `%LOCALAPPDATA%\\Brevia`로 폴백한다.

예전 버전(포터블 방식 — 실행 파일과 같은 폴더에 저장)을 쓰던 사용자를 위해, `C:\\Brevia`에
아직 데이터가 전혀 없는데 실행 파일 옆에 예전 데이터가 남아있으면 최초 실행 시 한 번만
복사해온다(원본은 삭제하지 않음 — `_migrate_from_legacy_location_if_needed` 참고).

일관성 원칙 (write-before-commit)
---------------------------------
모든 변경 메서드(upsert/delete/add_language/remove_language/set_language_active/
set_setting/import_file)는 "메모리 복사본을 수정 → 디스크에 성공적으로 쓴 뒤에만
실제 self.data/self.settings에 반영" 순서를 지킨다. 디스크 쓰기가 실패(디스크 가득 참,
권한 변경, 백신 잠금 등)하면 예외가 그대로 호출자에게 전파되고 메모리 상태는 이전
그대로 유지된다 — 절반만 반영된 상태가 남지 않는다.
"""
import copy
import csv
import datetime
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import uuid


class DuplicateAbbrError(ValueError):
    """이미 사용 중인 약어로 저장을 시도했을 때 발생."""


class CasefoldCollisionError(ValueError):
    """대소문자만 다른 약어가 이미 있는데 match_case=False(대소문자 무시) 상태에서
    저장/가져오기/설정변경을 시도했을 때 발생. 이 상태에서는 엔진이 casefold 기준
    dict를 만들어 매칭하므로, 나중에 저장된 쪽만 실제로 동작하고 GUI에는 둘 다
    있는 것처럼 보이는 혼란이 생긴다."""


def find_casefold_conflicts(abbrs):
    """약어 문자열 목록에서 대소문자만 다른 쌍을 찾아 (기존, 새로운) 튜플 리스트로 반환."""
    seen = {}
    conflicts = []
    for abbr in abbrs:
        folded = abbr.casefold()
        previous = seen.get(folded)
        if previous is not None and previous != abbr:
            conflicts.append((previous, abbr))
        else:
            seen[folded] = abbr
    return conflicts


def _default_base_dir():
    if getattr(sys, "frozen", False):
        return os.path.dirname(sys.executable)
    return os.path.dirname(os.path.abspath(__file__))


def _appdata_fallback_dir():
    root = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    d = os.path.join(root, "Brevia")
    os.makedirs(d, exist_ok=True)
    return d


FIXED_BASE_DIR = r"C:\Brevia"


def _resolve_base_dir():
    """데이터 위치를 항상 `C:\\Brevia`로 고정한다. 그 폴더 자체를 만들거나 쓸 수 없는
    예외적인 경우(회사 정책으로 C:\\ 루트 쓰기가 막힌 환경 등)에만 AppData로 폴백한다.

    쓰기 가능 여부 확인은 고정된 파일명을 쓰고 지우는 대신 tempfile.mkstemp로 유일한
    임시 파일을 만들어 확인한다 — 우연히 같은 이름의 기존 파일이 있어도 지우지 않는다.
    """
    try:
        os.makedirs(FIXED_BASE_DIR, exist_ok=True)
        fd, probe_path = tempfile.mkstemp(prefix=".brevia-write-test-", dir=FIXED_BASE_DIR)
        os.close(fd)
        os.unlink(probe_path)
        return FIXED_BASE_DIR
    except OSError as e:
        fallback = _appdata_fallback_dir()
        print(f"[store] '{FIXED_BASE_DIR}' 사용 불가({e}) → '{fallback}' 사용")
        return fallback


def _migrate_from_legacy_location_if_needed(base_dir):
    """`C:\\Brevia`(또는 그 폴백)에 아직 데이터가 하나도 없는데, 예전 포터블 방식(실행
    파일과 같은 폴더에 저장)으로 남아있는 실제 데이터가 있으면 최초 실행 시 한 번만
    옮겨온다. 새로 GitHub에서 내려받아 처음 실행하는 경우는 애초에 옮길 대상 파일이
    없으므로 이 함수는 아무것도 하지 않는다 — 항상 C:\\Brevia에서 새로 시작한다.

    복사이지 이동이 아니다: 원본은 그대로 남겨둬서, 혹시 이 판단이 틀렸거나(예: 같은
    실행 파일을 우연히 다른 위치에도 복사해 둔 경우) 문제가 생겨도 예전 데이터를 잃지
    않는다.
    """
    already_has_data = os.path.exists(os.path.join(base_dir, "settings.json")) or any(
        os.path.exists(os.path.join(base_dir, name))
        for name in ("snippets.json",)
    ) or any(
        re.fullmatch(r"snippets_[A-Za-z0-9_-]+\.json", name)
        for name in (os.listdir(base_dir) if os.path.isdir(base_dir) else [])
    )
    if already_has_data:
        return

    legacy_dir = _default_base_dir()
    if os.path.normcase(os.path.abspath(legacy_dir)) == os.path.normcase(os.path.abspath(base_dir)):
        return
    if not os.path.isdir(legacy_dir):
        return

    moved = []
    for name in os.listdir(legacy_dir):
        if name == "settings.json" or name == "snippets.json" or re.fullmatch(r"snippets_[A-Za-z0-9_-]+\.json", name):
            src = os.path.join(legacy_dir, name)
            if not os.path.isfile(src):
                continue
            try:
                shutil.copy2(src, os.path.join(base_dir, name))
                moved.append(name)
            except OSError as e:
                print(f"[store] 기존 데이터 이전 실패({name}): {e}")
    if moved:
        print(f"[store] 이전 버전의 데이터를 '{legacy_dir}' → '{base_dir}'로 옮겼습니다: {', '.join(moved)}")


BASE_DIR = _resolve_base_dir()
_migrate_from_legacy_location_if_needed(BASE_DIR)
SETTINGS_PATH = os.path.join(BASE_DIR, "settings.json")
LEGACY_PATH = os.path.join(BASE_DIR, "snippets.json")  # 구버전 단일 파일

DEFAULT_SETTINGS = {
    "enabled": True,
    "trigger_mode": "instant",   # "instant" 또는 "delimiter"
    "match_case": True,
    "languages": ["ko", "en"],        # 존재하는 언어 그룹
    "active_languages": ["ko", "en"],  # 매칭에 사용할 언어 그룹
}
_VALID_TRIGGER_MODES = ("instant", "delimiter")

DEFAULT_SNIPPETS = {
    "ko": [
        {"abbr": ";addr", "text": "서울특별시 OO구 OO로 123, 4층", "note": "회사 주소 (예시 - 직접 수정하세요)"},
        {"abbr": ";sig", "text": "감사합니다.\n(회사명) 드림", "note": "메일 서명"},
        {"abbr": ";date", "text": "오늘 날짜는 {date}입니다.", "note": "동적 날짜"},
        {"abbr": ";email", "text": "example@yourcompany.com", "note": "이메일 주소 (예시 - 직접 수정하세요)"},
        {"abbr": ";hi", "text": "안녕하세요, {cursor} 님께\n\n(회사명)입니다.", "note": "인사말"},
    ],
    "en": [
        {"abbr": ";br", "text": "Best regards,\nYour Company", "note": "email sign-off"},
        {"abbr": ";omw", "text": "On my way!", "note": "quick reply"},
        {"abbr": ";ty", "text": "Thank you so much for your help.", "note": "thanks"},
    ],
}


def _lang_path(lang):
    return os.path.join(BASE_DIR, f"snippets_{lang}.json")


# add_language/remove_language는 "스니펫 파일 발행/이동"과 "settings.json 커밋"
# 두 단계로 이뤄지는데, 그 사이(파일은 이미 바뀌었지만 settings는 아직 예전 상태)에
# 프로세스/기기가 강제로 멈추면 디스크와 settings.json이 서로 어긋난 상태로 남는다.
# 이 저널 파일에 진행 중인 트랜잭션을 기록해두면, 다음 시작 시 어긋난 상태를 감지해
# 자동으로 이어서 완료하거나 되돌릴 수 있다 — 사용자가 파일을 수동으로 지우거나
# 옮길 필요가 없다.
JOURNAL_PATH = os.path.join(BASE_DIR, "_lang_txn.json")


def _write_journal(obj):
    try:
        Store._atomic_write(JOURNAL_PATH, obj)
    except OSError as e:
        print(f"[store] 언어 트랜잭션 기록 실패(크래시 복구 없이 계속 진행): {e}")


def _read_journal():
    if not os.path.exists(JOURNAL_PATH):
        return None
    try:
        with open(JOURNAL_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except (json.JSONDecodeError, OSError):
        return None


def _clear_journal():
    try:
        os.remove(JOURNAL_PATH)
    except OSError:
        pass


def _valid_lang(lang):
    """언어 코드 검증 (파일명 안전용)."""
    return bool(re.fullmatch(r"[A-Za-z0-9_-]{1,20}", lang or ""))


def _timestamp():
    return datetime.datetime.now().strftime("%Y%m%d-%H%M%S")


def _unique_suffix():
    """같은 초 안에 여러 백업이 생겨도 서로 덮어쓰지 않도록 uuid를 덧붙인다."""
    return f"{_timestamp()}-{uuid.uuid4().hex[:8]}"


def _sanitize_snippets(raw, source_desc, warnings):
    """스니펫 배열 스키마 검증.

    반환값: (정리된 목록, destructive) — destructive는 형식이 잘못된 레코드를
    버렸거나 완전히 같은 약어를 병합해 원본과 다른 결과가 됐을 때 True가 된다
    (호출자가 원본 파일을 보존해야 하는 신호로 쓰인다).

    - 형식이 잘못된 항목은 건너뛰고 warnings에 기록한다 (destructive).
    - 완전히 동일한 약어가 여러 번 나오면 마지막 것만 남긴다(엔진의 dict 기반 매칭과
      동일한 결과가 되도록 — 이전에는 둘 다 남아 GUI/엔진이 서로 다른 값을 보여줬다)
      (destructive).
    - 대소문자만 다른 두 약어가 같이 있으면(대소문자 무시 모드에서 충돌 가능) 경고만
      남기고 둘 다 유지한다 — 대소문자 구분 모드에서는 정상적으로 다른 항목이라
      destructive로 치지 않는다.
    """
    destructive = False
    if not isinstance(raw, list):
        warnings.append(f"{source_desc}: 최상위 형식이 배열이 아니라 무시했습니다.")
        return [], True
    by_abbr = {}
    order = []
    for idx, item in enumerate(raw):
        if (not isinstance(item, dict)
                or not isinstance(item.get("abbr"), str) or not item["abbr"].strip()
                or not isinstance(item.get("text"), str)):
            warnings.append(f"{source_desc}: {idx}번째 항목 형식이 잘못되어 건너뛰었습니다: {item!r}")
            destructive = True
            continue
        note = item.get("note", "")
        abbr = item["abbr"]
        # enabled 필드가 없는 레코드(구버전 데이터)는 True로 취급 — 이 필드가 생기기 전
        # 저장된 모든 기존 약어가 도입 시점에 갑자기 꺼진 것처럼 보이면 안 되기 때문이다.
        enabled = item.get("enabled", True)
        if abbr in by_abbr:
            warnings.append(f"{source_desc}: 약어 '{abbr}' 이 중복되어 마지막 값으로 유지했습니다.")
            destructive = True
        else:
            order.append(abbr)
        by_abbr[abbr] = {
            "abbr": abbr, "text": item["text"], "note": note if isinstance(note, str) else "",
            "enabled": enabled if isinstance(enabled, bool) else True,
        }

    casefold_seen = {}
    for abbr in order:
        folded = abbr.casefold()
        if folded in casefold_seen and casefold_seen[folded] != abbr:
            warnings.append(
                f"{source_desc}: '{casefold_seen[folded]}' 와 '{abbr}' 는 대소문자만 달라 "
                "'대소문자 구분' 옵션을 끄면 충돌할 수 있습니다.")
        else:
            casefold_seen[folded] = abbr

    return [by_abbr[a] for a in order], destructive


class Store:
    def __init__(self):
        self._lock = threading.RLock()
        self.settings = copy.deepcopy(DEFAULT_SETTINGS)
        self.data = {}  # {lang: [snippet, ...]}
        self.load_warnings = []
        self.load()

    # ---------------- 로드/저장 ----------------
    def load(self):
        with self._lock:
            self.load_warnings = []
            self._load_settings()
            self._recover_language_transaction()
            self._migrate_legacy_if_needed()
            self._load_all_languages()
            self._recover_legacy_casefold_conflicts()

    def _recover_language_transaction(self):
        """이전 실행이 add_language/remove_language 도중에(파일은 이미 바뀌었지만
        settings.json 커밋 전에) 강제 종료됐다면, 여기서 남겨진 트랜잭션 저널을 보고
        일관된 상태로 정리한다. self.settings가 로드된 뒤, 언어별 스니펫 파일을
        읽기 전에 호출해야 한다."""
        journal = _read_journal()
        if not journal:
            return
        op = journal.get("operation")
        try:
            if op == "add":
                self._recover_add_transaction(journal)
            elif op == "remove":
                self._recover_remove_transaction(journal)
            else:
                self.load_warnings.append(f"알 수 없는 언어 트랜잭션 기록을 무시했습니다: {journal!r}")
        finally:
            _clear_journal()

    def _recover_add_transaction(self, journal):
        lang = journal.get("language")
        live_path = journal.get("live_path")
        if not lang or not live_path:
            return
        if not os.path.exists(live_path):
            return  # 파일 발행 전에 중단됨 — 디스크에 아무것도 안 남았으므로 그냥 무시
        if lang in self.settings.get("languages", []):
            return  # 이미 정상 완료됨(저널 정리만 안 됐던 경우)
        # 파일은 발행됐는데 settings 커밋 전에 중단됨 — 트랜잭션을 이어서 완료한다.
        candidate = copy.deepcopy(self.settings)
        candidate.setdefault("languages", []).append(lang)
        candidate.setdefault("active_languages", []).append(lang)
        try:
            self._atomic_write(SETTINGS_PATH, candidate)
            self.settings = candidate
            self.load_warnings.append(
                f"이전 실행이 중단되어 '{lang}' 언어 추가를 자동으로 이어서 완료했습니다.")
        except OSError as e:
            self.load_warnings.append(
                f"'{lang}' 언어 추가 복구 실패(파일은 '{live_path}'에 남아있고, "
                f"settings에는 아직 반영되지 않았습니다): {e}")

    def _recover_remove_transaction(self, journal):
        lang = journal.get("language")
        live_path = journal.get("live_path")
        backup_path = journal.get("backup_path")
        if not lang or not live_path or not backup_path:
            return
        if lang not in self.settings.get("languages", []):
            return  # settings 커밋까지 이미 완료됨 — 저널만 정리하면 됨
        if not os.path.exists(backup_path):
            return  # 백업이 없다 — 더 복구할 방법이 없으므로 그대로 둔다
        # 파일은 옮겨졌는데 settings 커밋 전에 중단됨 — 원래 자리로 되돌려 완전히 취소한다.
        try:
            os.replace(backup_path, live_path)
            self.load_warnings.append(
                f"이전 실행이 중단되어 '{lang}' 언어 제거를 취소하고 파일을 복원했습니다.")
        except OSError as e:
            self.load_warnings.append(
                f"'{lang}' 언어 제거 복구 실패 — 파일이 '{backup_path}'에 남아있습니다: {e}")

    def _recover_legacy_casefold_conflicts(self):
        """match_case=False로 저장된 상태에서, 이미 저장된 데이터(예: 이 안전장치가
        생기기 전에 저장됐거나 파일을 직접 편집해 들어온 데이터)에 대소문자만 다른
        약어가 있으면 엔진이 하나만 실제로 매칭하는 혼란이 생긴다. 시작 시 감지해
        안전한 기본값(대소문자 구분)으로 되돌리고 경고를 남긴다 — 사용자가 직접
        충돌을 해소한 뒤 다시 끄도록 유도한다."""
        if self.settings.get("match_case", True):
            return
        conflicts = self.all_casefold_conflicts()
        if not conflicts:
            return
        pairs = ", ".join(f"'{a}'~'{b}'" for a, b in conflicts[:5])
        more = f" 외 {len(conflicts) - 5}건" if len(conflicts) > 5 else ""
        self.load_warnings.append(
            "대소문자만 다른 약어 충돌이 있어 '대소문자 구분'을 다시 켰습니다: "
            f"{pairs}{more}. 충돌을 해소한 뒤 설정에서 다시 끌 수 있습니다.")
        try:
            self.set_setting("match_case", True)
        except OSError as e:
            self.load_warnings.append(f"'대소문자 구분' 복구값 저장 실패: {e}")
            self.settings["match_case"] = True  # 최소한 이번 실행 중에는 안전하게 동작

    @staticmethod
    def _backup_corrupt(path):
        if not os.path.exists(path):
            return None
        backup = f"{path}.corrupt-{_unique_suffix()}"
        try:
            os.replace(path, backup)
            print(f"[store] 손상된 파일을 백업했습니다: {backup}")
            return backup
        except OSError as e:
            print(f"[store] 손상 파일 백업 실패: {e}")
            return None

    def _load_settings(self):
        if not os.path.exists(SETTINGS_PATH):
            self.settings = copy.deepcopy(DEFAULT_SETTINGS)
            return
        try:
            with open(SETTINGS_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError) as e:
            self.load_warnings.append(f"설정 파일이 손상되어 기본값으로 복구했습니다: {e}")
            self._backup_corrupt(SETTINGS_PATH)
            self.settings = copy.deepcopy(DEFAULT_SETTINGS)
            return
        if not isinstance(data, dict):
            self.load_warnings.append("설정 파일 구조가 올바르지 않아(dict 아님) 기본값으로 복구했습니다.")
            self._backup_corrupt(SETTINGS_PATH)
            self.settings = copy.deepcopy(DEFAULT_SETTINGS)
            return

        self.settings = self._validate_settings(data)

    def _validate_settings(self, data):
        """필드별로 엄격하게 타입/값을 검증한다. 알 수 없는 키는 버리고(재저장 시
        영구 보존되지 않도록), 잘못된 값은 기본값으로 대체하며 경고를 남긴다."""
        result = copy.deepcopy(DEFAULT_SETTINGS)

        if isinstance(data.get("enabled"), bool):
            result["enabled"] = data["enabled"]
        elif "enabled" in data:
            self.load_warnings.append("enabled 값이 올바르지 않아(bool 아님) 기본값을 사용합니다.")

        if isinstance(data.get("match_case"), bool):
            result["match_case"] = data["match_case"]
        elif "match_case" in data:
            self.load_warnings.append("match_case 값이 올바르지 않아(bool 아님) 기본값을 사용합니다.")

        if data.get("trigger_mode") in _VALID_TRIGGER_MODES:
            result["trigger_mode"] = data["trigger_mode"]
        elif "trigger_mode" in data:
            self.load_warnings.append("trigger_mode 값이 올바르지 않아 기본값을 사용합니다.")

        langs = data.get("languages")
        if isinstance(langs, list) and langs and all(isinstance(l, str) and _valid_lang(l) for l in langs):
            deduped = list(dict.fromkeys(langs))
            result["languages"] = deduped
            if len(deduped) != len(langs):
                self.load_warnings.append("languages 목록의 중복 항목을 제거했습니다.")
        elif "languages" in data:
            self.load_warnings.append("languages 형식이 올바르지 않아 기본값을 사용합니다.")

        active = data.get("active_languages")
        if isinstance(active, list) and all(isinstance(l, str) for l in active):
            valid_active = list(dict.fromkeys(l for l in active if l in result["languages"]))
            result["active_languages"] = valid_active
            if len(valid_active) != len(set(active)):
                self.load_warnings.append("active_languages 중 존재하지 않는 언어를 제외했습니다.")
        else:
            result["active_languages"] = list(result["languages"])
            if "active_languages" in data:
                self.load_warnings.append("active_languages 형식이 올바르지 않아 기본값을 사용합니다.")

        return result

    def _migrate_legacy_if_needed(self):
        """구버전 snippets.json(단일 파일)을 언어별 구조로 이전."""
        has_new = any(os.path.exists(_lang_path(l)) for l in self.settings.get("languages", []))
        if has_new or not os.path.exists(LEGACY_PATH):
            return
        try:
            with open(LEGACY_PATH, "r", encoding="utf-8") as f:
                old = json.load(f)
            old_settings = old.get("settings", {}) if isinstance(old, dict) else {}
            self.settings = {**self.settings, **{k: v for k, v in old_settings.items()
                                                 if k in DEFAULT_SETTINGS and k not in ("languages", "active_languages")}}
            old_snips = old.get("snippets", []) if isinstance(old, dict) else []
            # 구버전 스니펫은 기본 언어 'ko'로 이전. 원본은 어차피 아래에서
            # snippets.json.migrated 로 보존되므로 별도 destructive 백업은 불필요.
            self.data["ko"], _ = _sanitize_snippets(old_snips, LEGACY_PATH, self.load_warnings)
            self._atomic_write(_lang_path("ko"), {"snippets": self.data["ko"]})
            self._atomic_write(SETTINGS_PATH, self.settings)
            os.replace(LEGACY_PATH, LEGACY_PATH + ".migrated")
            print("[store] 구버전 snippets.json → snippets_ko.json 로 이전 완료")
        except (json.JSONDecodeError, OSError) as e:
            self.load_warnings.append(f"구버전 데이터 이전 실패: {e}")

    def _load_all_languages(self):
        langs = self.settings.get("languages", ["ko"])
        any_file = False
        for lang in langs:
            path = _lang_path(lang)
            if not os.path.exists(path):
                self.data.setdefault(lang, [])
                continue
            any_file = True
            try:
                with open(path, "r", encoding="utf-8") as f:
                    raw_text = f.read()
                raw = json.loads(raw_text)
            except (json.JSONDecodeError, OSError) as e:
                self.load_warnings.append(f"'{lang}' 스니펫 파일이 손상되어 백업 후 빈 목록으로 시작합니다: {e}")
                self._backup_corrupt(path)
                self.data[lang] = []
                continue
            if not isinstance(raw, dict):
                self.load_warnings.append(f"'{lang}' 스니펫 파일 구조가 올바르지 않아 백업 후 빈 목록으로 시작합니다.")
                self._backup_corrupt(path)
                self.data[lang] = []
                continue

            sanitized, destructive = _sanitize_snippets(
                raw.get("snippets", []), f"snippets_{lang}.json", self.load_warnings)
            if destructive:
                # 레코드가 실제로 버려지거나 병합됐다 — 지금 그대로 보존해둔 뒤(원본은
                # 그대로 남음), 백업이 성공한 경우에만 정리된 결과를 live 파일에 다시
                # 써서 다음 시작 때 같은 복구/경고가 반복되지 않게 한다. 백업에 실패하면
                # 근거가 없어지므로 live 파일은 건드리지 않는다(메모리에는 정리된 값만
                # 반영되지만, 디스크의 원본은 안전하게 보존된다).
                backup_path = f"{path}.corrupt-{_unique_suffix()}"
                backed_up = False
                try:
                    with open(backup_path, "w", encoding="utf-8") as f:
                        f.write(raw_text)
                    backed_up = True
                    self.load_warnings.append(
                        f"'{lang}' 원본을 보존했습니다: {os.path.basename(backup_path)}")
                except OSError as e:
                    self.load_warnings.append(f"'{lang}' 원본 보존 실패: {e}")

                if backed_up:
                    try:
                        self._atomic_write(path, {"snippets": sanitized})
                    except OSError as e:
                        self.load_warnings.append(
                            f"'{lang}' 정리된 스니펫을 다시 쓰지 못해 다음 시작 시 같은 "
                            f"복구가 반복될 수 있습니다: {e}")
            self.data[lang] = sanitized
        # 언어별 파일이 하나도 없으면(최초 실행, 구버전 이전도 없었음) 기본 스니펫 생성
        if not any_file:
            self.data = {l: copy.deepcopy(DEFAULT_SNIPPETS.get(l, [])) for l in langs}
            self._save_all_unlocked()

    def _save_all_unlocked(self):
        self._atomic_write(SETTINGS_PATH, self.settings)
        for lang in self.settings.get("languages", []):
            self._atomic_write(_lang_path(lang), {"snippets": self.data.get(lang, [])})

    @staticmethod
    def _atomic_write(path, obj):
        tmp = f"{path}.{os.getpid()}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(obj, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        except Exception:
            # json.dump나 os.replace가 실패해도 임시 파일이 계속 남지 않게 정리한다.
            try:
                os.remove(tmp)
            except OSError:
                pass
            raise

    # ---------------- 조회 ----------------
    def languages(self):
        with self._lock:
            return list(self.settings.get("languages", []))

    def active_languages(self):
        with self._lock:
            langs = self.settings.get("languages", [])
            active = self.settings.get("active_languages", langs)
            return [l for l in langs if l in active]

    def all(self, lang):
        with self._lock:
            return list(self.data.get(lang, []))

    def get_map(self):
        """엔진 매칭용 {약어: 텍스트}. 활성 언어들을 순서대로 합침(뒤가 우선).
        개별적으로 꺼둔(enabled=False) 항목은 제외한다."""
        with self._lock:
            m = {}
            for lang in self.active_languages():
                for s in self.data.get(lang, []):
                    if s.get("abbr") and s.get("enabled", True):
                        m[s["abbr"]] = s["text"]
            return m

    # ---------------- 스니펫 CRUD (write-before-commit) ----------------
    def _casefold_conflict(self, abbr, exclude_lang=None):
        """abbr가 exclude_lang을 제외한 다른 언어에 이미 등록된 약어와 casefold
        충돌하는지 확인한다. 충돌하는 기존 약어 문자열을 반환하거나 없으면 None."""
        folded = abbr.casefold()
        for lang_name, snippets in self.data.items():
            if lang_name == exclude_lang:
                continue
            for s in snippets:
                if s["abbr"] != abbr and s["abbr"].casefold() == folded:
                    return s["abbr"]
        return None

    def all_casefold_conflicts(self):
        """현재 저장된 모든 언어의 약어를 통틀어 casefold 충돌 쌍을 찾는다.
        match_case를 끄기 전에 미리 확인하는 용도."""
        all_abbrs = [s["abbr"] for snippets in self.data.values() for s in snippets]
        return find_casefold_conflicts(all_abbrs)

    def upsert(self, lang, abbr, text, note="", original_abbr=None):
        """새 항목 추가 또는 기존 항목(original_abbr) 수정.

        같은 언어 안에서 다른 항목이 이미 쓰고 있는 약어로 저장하려 하면
        DuplicateAbbrError 를 발생시킨다. match_case(대소문자 구분)가 꺼져 있으면,
        언어를 가리지 않고 대소문자만 다른 약어와 충돌해도 CasefoldCollisionError를
        발생시킨다 — 그런 상태에서 엔진은 casefold 기준 dict로 매칭하므로 나중에
        저장된 쪽만 실제로 동작하는 혼란이 생기기 때문이다. 디스크 쓰기가 성공한
        뒤에만 메모리에 반영한다.
        """
        with self._lock:
            candidate = copy.deepcopy(self.data.get(lang, []))
            editing_existing = original_abbr is not None
            for s in candidate:
                is_same_item = editing_existing and s["abbr"] == original_abbr
                if s["abbr"] == abbr and not is_same_item:
                    raise DuplicateAbbrError(abbr)

            if not self.settings.get("match_case", True):
                folded = abbr.casefold()
                same_lang_conflict = next(
                    (s["abbr"] for s in candidate
                     if s["abbr"] != abbr and s["abbr"].casefold() == folded
                     and not (editing_existing and s["abbr"] == original_abbr)),
                    None)
                conflict = same_lang_conflict or self._casefold_conflict(abbr, exclude_lang=lang)
                if conflict is not None:
                    raise CasefoldCollisionError(f"{conflict}|{abbr}")

            found = False
            if editing_existing:
                for s in candidate:
                    if s["abbr"] == original_abbr:
                        s["abbr"], s["text"], s["note"] = abbr, text, note
                        found = True
                        break
            if not found:
                candidate.append({"abbr": abbr, "text": text, "note": note, "enabled": True})

            self._atomic_write(_lang_path(lang), {"snippets": candidate})  # 실패 시 예외, self.data 그대로
            self.data[lang] = candidate

    def delete(self, lang, abbr):
        with self._lock:
            candidate = [s for s in self.data.get(lang, []) if s["abbr"] != abbr]
            self._atomic_write(_lang_path(lang), {"snippets": candidate})
            self.data[lang] = candidate

    def set_enabled(self, lang, abbr, enabled):
        """스니펫 하나를 켜거나 끈다(항목 자체는 삭제하지 않고 매칭에서만 제외).
        약어를 찾지 못하면 조용히 아무 일도 하지 않는다(다른 뷰가 갱신 전 상태로
        토글을 눌러도 안전하게 무시)."""
        with self._lock:
            candidate = copy.deepcopy(self.data.get(lang, []))
            found = False
            for s in candidate:
                if s["abbr"] == abbr:
                    s["enabled"] = bool(enabled)
                    found = True
                    break
            if not found:
                return
            self._atomic_write(_lang_path(lang), {"snippets": candidate})
            self.data[lang] = candidate

    # ---------------- 언어 그룹 (write-before-commit) ----------------
    def add_language(self, lang):
        """새 언어 그룹을 추가한다. settings.json과 새 스니펫 파일 양쪽을 하나의
        논리적 트랜잭션으로 취급한다.

        순서가 중요하다: 스니펫 파일을 먼저 정식 경로에 발행하고, 그 다음에
        settings.json을 갱신한다. 반대 순서(예전 방식)로 하면 "settings.json 갱신은
        성공했는데 파일 발행이 실패"하는 경우, 디스크에는 존재하지 않는 언어 파일을
        참조하는 settings.json이 남는다. 지금 순서라면 그 실패 시점에는 아직
        settings.json을 건드리지 않았으므로 그대로 예외만 던지면 되고, 파일 발행
        뒤에 settings 쓰기가 실패하는 경우에만 방금 발행한 파일을 되돌리면 디스크와
        메모리가 항상 서로 일치한다.

        중요: 발행에는 `os.replace`가 아니라 `os.rename`을 쓴다. `os.replace`는
        대상이 이미 있으면 조용히 덮어쓰므로, 이전에 실패한 트랜잭션이 남긴 고아
        파일이나 사용자가 복원해 둔 파일이 있으면 그 값어치 있는 데이터를 빈
        목록으로 덮어써 버릴 위험이 있다. 그래서 발행 전에 대상 파일이 이미 있으면
        아예 거부하고, `os.rename`으로 한 번 더 방어한다(대상이 있으면 실패하는
        게 보장된 동작). settings 쓰기 실패로 롤백할 때 지우는 파일은 우리가 방금
        새로 만들었다고 확신할 수 있는 파일뿐이다.
        """
        if not _valid_lang(lang):
            raise ValueError("언어 코드는 영문/숫자/-/_ 1~20자만 가능합니다.")
        with self._lock:
            if lang in self.settings["languages"]:
                return
            settings_candidate = copy.deepcopy(self.settings)
            settings_candidate["languages"].append(lang)
            settings_candidate.setdefault("active_languages", []).append(lang)

            final_path = _lang_path(lang)
            if os.path.exists(final_path):
                # settings.json에는 이 언어가 없는데 파일은 이미 존재 — 이전에 실패한
                # 트랜잭션이 남긴 고아 파일이거나 사용자가 복원한 파일일 수 있다.
                # 값어치를 알 수 없는 기존 데이터를 함부로 덮어쓰지 않는다.
                raise OSError(
                    f"'{lang}' 스니펫 파일이 이미 존재합니다({final_path}). "
                    "이 파일을 다른 이름으로 옮기거나 지운 뒤 다시 시도하세요.")

            # 파일 발행/settings 커밋 사이에 프로세스가 강제 종료돼도 다음 시작 시
            # _recover_language_transaction()이 이 저널을 보고 이어서 완료하거나
            # 되돌릴 수 있도록 진행 상황을 기록해둔다.
            _write_journal({
                "operation": "add",
                "language": lang,
                "phase": "prepared",
                "live_path": final_path,
            })

            staging_path = f"{final_path}.{os.getpid()}.new"
            self._atomic_write(staging_path, {"snippets": []})  # 아직 정식 경로 아님
            try:
                os.rename(staging_path, final_path)  # 대상이 있으면 실패(덮어쓰지 않음)
            except OSError:
                try:
                    os.remove(staging_path)
                except OSError:
                    pass
                _clear_journal()
                raise

            _write_journal({
                "operation": "add",
                "language": lang,
                "phase": "file_committed",
                "live_path": final_path,
            })

            try:
                self._atomic_write(SETTINGS_PATH, settings_candidate)
            except OSError:
                # settings 반영 실패 — 방금 새로 만든 파일이 확실하므로 안전하게 되돌린다
                try:
                    os.remove(final_path)
                except OSError:
                    pass
                _clear_journal()
                raise

            _clear_journal()
            self.settings = settings_candidate
            self.data.setdefault(lang, [])

    def remove_language(self, lang):
        """언어 그룹을 제거한다. 스니펫 파일을 백업 이름으로 옮기는 것과
        settings.json 갱신을 하나의 트랜잭션으로 다룬다.

        파일을 먼저 백업 이름으로 옮기고, 그 다음 settings.json을 갱신한다. 파일
        이름변경이 실패하면 그 시점에는 아직 아무것도 바뀌지 않았으므로 그대로 예외를
        던진다. settings 갱신이 실패하면 방금 옮긴 파일을 원래 이름으로 되돌려,
        "설정에는 없는데 파일은 삭제된" 또는 "이미 삭제 완료라고 보고했는데 실제로는
        파일이 그대로라 재추가 시 덮어써지는" 모순이 생기지 않게 한다.
        """
        with self._lock:
            if lang not in self.settings["languages"]:
                return
            settings_candidate = copy.deepcopy(self.settings)
            settings_candidate["languages"] = [l for l in settings_candidate["languages"] if l != lang]
            settings_candidate["active_languages"] = [
                l for l in settings_candidate.get("active_languages", []) if l != lang]

            path = _lang_path(lang)
            backup = f"{path}.removed-{_unique_suffix()}"
            moved = False
            if os.path.exists(path):
                # 파일 이동/settings 커밋 사이에 강제 종료돼도 다음 시작 시
                # _recover_language_transaction()이 이어서 되돌릴 수 있도록 기록한다.
                _write_journal({
                    "operation": "remove",
                    "language": lang,
                    "phase": "prepared",
                    "live_path": path,
                    "backup_path": backup,
                })
                os.replace(path, backup)  # 실패하면 여기서 예외, 이후 아무것도 안 함
                moved = True
                _write_journal({
                    "operation": "remove",
                    "language": lang,
                    "phase": "file_moved",
                    "live_path": path,
                    "backup_path": backup,
                })

            try:
                self._atomic_write(SETTINGS_PATH, settings_candidate)
            except OSError:
                if moved:
                    try:
                        os.replace(backup, path)  # 롤백: 옮긴 파일을 원래 자리로
                    except OSError as rollback_error:
                        print(f"[store] '{lang}' 제거 롤백 실패 — "
                              f"파일이 '{backup}'에 남아있습니다: {rollback_error}")
                _clear_journal()
                raise

            _clear_journal()
            self.settings = settings_candidate
            self.data.pop(lang, None)

    def set_language_active(self, lang, active):
        with self._lock:
            act = set(self.settings.get("active_languages", []))
            if active:
                act.add(lang)
            else:
                act.discard(lang)
            candidate = copy.deepcopy(self.settings)
            candidate["active_languages"] = [l for l in candidate["languages"] if l in act]

            self._atomic_write(SETTINGS_PATH, candidate)
            self.settings = candidate

    # ---------------- 설정 (write-before-commit) ----------------
    def set_setting(self, key, value):
        with self._lock:
            candidate = copy.deepcopy(self.settings)
            candidate[key] = value

            self._atomic_write(SETTINGS_PATH, candidate)
            self.settings = candidate

    # ---------------- 가져오기 / 내보내기 ----------------
    def export(self, lang, path):
        """해당 언어의 스니펫을 JSON 또는 CSV로 내보냄 (확장자로 판단)."""
        with self._lock:
            snips = list(self.data.get(lang, []))
        if path.lower().endswith(".csv"):
            with open(path, "w", encoding="utf-8-sig", newline="") as f:
                w = csv.writer(f)
                w.writerow(["abbr", "text", "note"])
                for s in snips:
                    w.writerow([s.get("abbr", ""), s.get("text", ""), s.get("note", "")])
        else:
            self._atomic_write(path, {"language": lang, "snippets": snips})

    def import_file(self, lang, path, overwrite=True):
        """JSON/CSV에서 스니펫을 읽어 해당 언어에 병합.

        전체 레코드를 먼저 검증/병합한 뒤 디스크에 성공적으로 쓴 경우에만
        메모리(self.data)에 반영한다 — 중간에 실패해도 기존 상태가 보존된다.

        overwrite=True 면 같은 약어를 새 내용으로 덮어씀, False 면 기존 유지.
        match_case(대소문자 구분)가 꺼져 있으면, 이미 있는(다른 언어 포함) 약어나
        이번 가져오기에서 먼저 처리된 약어와 대소문자만 다른 레코드는 건너뛴다.
        반환: (추가/갱신 건수, 건너뛴 건수(중복), 무효 레코드 건수, casefold 충돌 건수)
        """
        raw_items = self._read_import(path)
        parsed = []
        invalid = 0
        for item in raw_items:
            if not isinstance(item, dict):
                invalid += 1
                continue
            abbr = item.get("abbr")
            text = item.get("text", "")
            if not isinstance(abbr, str) or not abbr.strip() or not isinstance(text, str):
                invalid += 1
                continue
            note = item.get("note", "")
            enabled = item.get("enabled", True)
            parsed.append({
                "abbr": abbr.strip(),
                "text": text,
                "note": note if isinstance(note, str) else "",
                "enabled": enabled if isinstance(enabled, bool) else True,
            })

        with self._lock:
            candidate = copy.deepcopy(self.data.get(lang, []))
            index = {s["abbr"]: s for s in candidate}
            match_case = self.settings.get("match_case", True)
            added = skipped = casefold_conflicts = 0
            for s in parsed:
                if s["abbr"] in index:
                    if overwrite:
                        index[s["abbr"]]["text"] = s["text"]
                        index[s["abbr"]]["note"] = s["note"]
                        added += 1
                    else:
                        skipped += 1
                    continue

                if not match_case:
                    folded = s["abbr"].casefold()
                    conflict = next(
                        (existing for existing in index if existing.casefold() == folded), None)
                    if conflict is None:
                        conflict = self._casefold_conflict(s["abbr"], exclude_lang=lang)
                    if conflict is not None:
                        casefold_conflicts += 1
                        continue

                candidate.append(s)
                index[s["abbr"]] = s
                added += 1

            self._atomic_write(_lang_path(lang), {"snippets": candidate})  # 실패 시 예외 → self.data 는 그대로
            self.data[lang] = candidate
        return added, skipped, invalid, casefold_conflicts

    @staticmethod
    def _read_import(path):
        if path.lower().endswith(".csv"):
            rows = []
            with open(path, "r", encoding="utf-8-sig", newline="") as f:
                reader = csv.DictReader(f)
                for r in reader:
                    # 헤더가 abbr/text/note 가 아닐 수도 있으니 관대하게 처리
                    lower = {(k or "").strip().lower(): v for k, v in r.items()}
                    rows.append({
                        "abbr": lower.get("abbr") or lower.get("약어") or "",
                        "text": lower.get("text") or lower.get("확장") or lower.get("내용") or "",
                        "note": lower.get("note") or lower.get("설명") or "",
                    })
            return rows
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            return data.get("snippets", [])
        if isinstance(data, list):
            return data
        return []
