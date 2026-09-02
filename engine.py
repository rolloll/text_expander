"""텍스트 대치 핵심 엔진.

동작 원리
---------
1. keyboard 라이브러리로 전역 키보드 후크를 걸어 입력을 버퍼에 쌓는다.
2. 버퍼 끝이 등록된 약어와 일치하면(instant 모드) 또는 구분자 입력 시(delimiter 모드)
   해당 약어를 확장한다.
3. 확장 = [백스페이스 + 유니코드 텍스트 + 커서이동]을 하나의 SendInput 배치로 한 번에 전송.
   클립보드를 전혀 거치지 않으므로 사용자의 클립보드 내용을 건드리지 않는다.
4. 마우스 클릭, 포커스 창/컨트롤 변경, 인식되지 않는 키 입력이 감지되면 버퍼를 즉시
   리셋한다 — 다른 위치/창에서 이어 타이핑해도 이전 입력이 실수로 확장되지 않도록 한다.
5. IMM32로 확인 가능한 경우에 한해, 한글 등 네이티브 IME 조합 모드일 때는 확장을
   취소한다 — 물리 키 개수와 화면에 보이는 글자 수가 다르므로 백스페이스 개수를
   신뢰할 수 없기 때문이다.

한글 관련 주의
--------------
Windows 저수준 키보드 후크는 IME가 조합하기 '전'의 물리 키를 본다. 따라서 한글로 직접
타이핑하는 약어는 잡히지 않는다. 약어는 라틴/기호(예: ';addr')로 두고, 확장 결과에
한글을 넣는 방식을 권장한다. (확장 텍스트의 한글은 완벽히 지원된다.)

5)의 IME 조합 감지는 어디까지나 "확인 가능할 때만 막는" 보조 안전장치이지, 이것에
의존해서는 안 된다. 한글 Windows에서는 시스템 기본 레이아웃 자체가 IME라서 대부분의
창이 `ImmIsIME`상 "IME 레이아웃"으로 잡히고, 게다가 Windows 8 이후 대부분의 앱(터미널,
크롬/엣지, 워드 등)은 TSF를 써서 레거시 IMM32 컨텍스트를 아예 만들지 않는다. 그래서
컨텍스트를 못 구하는 게 아주 흔한 정상 상황이며, 이 경우 "조합 중인지 알 수 없음"을
차단으로 처리하면 한글 Windows에서 사실상 전체 기능이 죽어버린다(실제로 이 문제가
있었다). 따라서 컨텍스트를 못 구하면 막지 않고, 실제로 컨텍스트를 얻었는데 상태 조회
자체가 실패하는 이례적인 경우에만 안전하게 막는다. 결국 약어를 기호로 시작하는 습관이
여전히 1차적이고 가장 확실한 예방책이다.
"""
import ctypes
from ctypes import wintypes
import threading
import time
import datetime
import traceback

import keyboard
import mouse
import pyperclip

# Shift와 함께 눌렀을 때 바뀌는 기호 (US 배열 기준, 한글 키보드도 물리적으로 동일)
SHIFT_MAP = {
    "1": "!", "2": "@", "3": "#", "4": "$", "5": "%", "6": "^", "7": "&",
    "8": "*", "9": "(", "0": ")", "-": "_", "=": "+", "[": "{", "]": "}",
    "\\": "|", ";": ":", "'": "\"", ",": "<", ".": ">", "/": "?", "`": "~",
}

_SHIFT_NAMES = ("shift", "left shift", "right shift")
_CTRL_NAMES = ("ctrl", "left ctrl", "right ctrl")
_ALT_NAMES = ("alt", "left alt", "right alt", "alt gr")

# 구분자로 취급하는 문자 (delimiter 모드에서 확장 트리거).
# Enter/Tab은 포함하지 않는다 — 우리 후크는 원본 키 입력을 가로채지 못하므로, 그
# 키의 원래 동작(폼 제출/메시지 전송/포커스 이동 등)이 우리가 반응하기 전에 이미
# 대상 앱에서 일어났을 수 있다. 그 뒤에 지우고 다시 채워 넣는 방식으로는 되돌릴 수
# 없으므로 아예 트리거로 쓰지 않는다.
DELIMITERS = set(" .,;:!?)]}\"'")

MIN_BUFFER = 40  # 버퍼 기본/최소 길이. 등록된 약어 중 가장 긴 것에 맞춰 동적으로 늘어난다.

WATCHDOG_INTERVAL = 20.0  # 보조 물리입력 감시 후크 상태를 주기적으로 재확인하는 간격(초).


# ---------------------------------------------------------------------------
# Win32 API 바인딩
# ---------------------------------------------------------------------------
# use_last_error=True로 로드해야 ctypes.get_last_error()가 이 DLL 호출들이 남긴
# 스레드-로컬 오류 코드를 신뢰성 있게 반영한다. windll.user32 처럼 캐시된 핸들로
# 접근하면 이 플래그가 꺼진 상태라 GetLastError 값이 오래되거나 0으로 보일 수 있다.
user32 = ctypes.WinDLL("user32", use_last_error=True)
imm32 = ctypes.WinDLL("imm32", use_last_error=True)

_ULONG_PTR = ctypes.c_size_t  # dwExtraInfo는 포인터 크기의 불투명 값(ULONG_PTR)


class _KeyBdInput(ctypes.Structure):
    _fields_ = [("wVk", ctypes.c_ushort),
                ("wScan", ctypes.c_ushort),
                ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong),
                ("dwExtraInfo", _ULONG_PTR)]


class _HardwareInput(ctypes.Structure):
    _fields_ = [("uMsg", ctypes.c_ulong),
                ("wParamL", ctypes.c_short),
                ("wParamH", ctypes.c_ushort)]


class _MouseInput(ctypes.Structure):
    _fields_ = [("dx", ctypes.c_long),
                ("dy", ctypes.c_long),
                ("mouseData", ctypes.c_ulong),
                ("dwFlags", ctypes.c_ulong),
                ("time", ctypes.c_ulong),
                ("dwExtraInfo", _ULONG_PTR)]


class _InputUnion(ctypes.Union):
    _fields_ = [("ki", _KeyBdInput), ("mi", _MouseInput), ("hi", _HardwareInput)]


class _Input(ctypes.Structure):
    _fields_ = [("type", ctypes.c_ulong), ("union", _InputUnion)]


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _GUIThreadInfo(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_ulong),
        ("flags", ctypes.c_ulong),
        ("hwndActive", ctypes.c_void_p),
        ("hwndFocus", ctypes.c_void_p),
        ("hwndCapture", ctypes.c_void_p),
        ("hwndMenuOwner", ctypes.c_void_p),
        ("hwndMoveSize", ctypes.c_void_p),
        ("hwndCaret", ctypes.c_void_p),
        ("rcCaret", _RECT),
    ]


user32.SendInput.argtypes = [ctypes.c_uint, ctypes.POINTER(_Input), ctypes.c_int]
user32.SendInput.restype = ctypes.c_uint
user32.GetForegroundWindow.restype = ctypes.c_void_p
user32.GetGUIThreadInfo.argtypes = [ctypes.c_ulong, ctypes.POINTER(_GUIThreadInfo)]
user32.GetGUIThreadInfo.restype = ctypes.c_bool
user32.GetKeyboardLayout.argtypes = [ctypes.c_ulong]
user32.GetKeyboardLayout.restype = ctypes.c_void_p
user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong)]
user32.GetWindowThreadProcessId.restype = ctypes.c_ulong
user32.GetAsyncKeyState.argtypes = [ctypes.c_int]
user32.GetAsyncKeyState.restype = ctypes.c_short
user32.MapVirtualKeyW.argtypes = [ctypes.c_uint, ctypes.c_uint]
user32.MapVirtualKeyW.restype = ctypes.c_uint
imm32.ImmIsIME.argtypes = [ctypes.c_void_p]
imm32.ImmIsIME.restype = ctypes.c_bool
imm32.ImmGetContext.argtypes = [ctypes.c_void_p]
imm32.ImmGetContext.restype = ctypes.c_void_p
imm32.ImmReleaseContext.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
imm32.ImmGetCompositionStringW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
imm32.ImmGetCompositionStringW.restype = ctypes.c_long

_INPUT_KEYBOARD = 1
_KEYEVENTF_UNICODE = 0x0004
_KEYEVENTF_KEYUP = 0x0002
_MAPVK_VK_TO_VSC = 0
_VK_BACK = 0x08
_VK_TAB = 0x09
_VK_RETURN = 0x0D
_VK_LEFT = 0x25
_VK_SHIFT = 0x10
_VK_CONTROL = 0x11
_VK_MENU = 0x12
_VK_LWIN = 0x5B
_VK_RWIN = 0x5C
_GCS_COMPSTR = 0x0008
_extra = ctypes.c_ulong(0)
# 우리가 SendInput으로 보내는 모든 키 이벤트의 dwExtraInfo에 이 고유 마커 값(모듈
# 전역 `_extra`의 메모리 주소)을 실어 보낸다. 아래 SelfEventMonitor가 이 값을 읽어
# 실제 물리 입력과 우리 자신이 보낸 이벤트를 구분한다.
_SELF_EVENT_MARKER = ctypes.addressof(_extra)
_scan_code_cache = {}


def _scan_code_for(vk):
    """VK 코드에 대응하는 하드웨어 스캔 코드를 조회(캐시)한다.

    유니코드가 아닌 가상 키(백스페이스/엔터/방향키 등) 이벤트는 wVk만 채우고 wScan을
    0으로 둬도 대부분 동작하지만, 스캔 코드를 실제 값으로 채워주면 스캔 코드를 직접
    읽는 일부 앱/게임/웹 입력 프레임워크와의 호환성이 더 좋아진다."""
    if vk not in _scan_code_cache:
        _scan_code_cache[vk] = user32.MapVirtualKeyW(vk, _MAPVK_VK_TO_VSC)
    return _scan_code_cache[vk]


_MAPVK_VSC_TO_VK = 1
_vk_code_cache = {}


def _vk_for_scan(scan):
    """스캔 코드를 가상 키 코드(vk)로 역변환한다(캐시). `_scan_code_for`의 반대 방향.

    확장을 트리거한 키의 vk를 알아내 SelfEventMonitor의 물리 눌림 집합에 미리
    등록해두는 용도(Engine._expand 참고) — 두 독립된 후크 스레드가 같은 물리
    keydown을 서로 다른 타이밍에 관측하면서 생기는 경쟁을 막기 위함이다."""
    if scan not in _vk_code_cache:
        _vk_code_cache[scan] = user32.MapVirtualKeyW(scan, _MAPVK_VSC_TO_VK)
    return _vk_code_cache[scan]


def _vk_pair(vk):
    scan = _scan_code_for(vk)
    down = _Input(_INPUT_KEYBOARD, _InputUnion(ki=_KeyBdInput(vk, scan, 0, 0, _SELF_EVENT_MARKER)))
    up = _Input(_INPUT_KEYBOARD, _InputUnion(ki=_KeyBdInput(vk, scan, _KEYEVENTF_KEYUP, 0, _SELF_EVENT_MARKER)))
    return [down, up]


def _shift_combo_pair(vk):
    """Shift를 누른 채로 vk를 누르고 뗀 뒤 Shift도 뗀다 (예: Shift+Enter).

    채팅/문서 앱 대부분(카카오톡, 슬랙, 팀즈, Notion 등)은 '그냥 Enter=전송/제출,
    Shift+Enter=줄바꿈' 관례를 따른다. 일반 멀티라인 텍스트 상자는 Shift 여부와
    무관하게 Enter를 줄바꿈으로 처리하므로, Shift+Enter로 보내면 두 경우 모두
    안전하게 줄바꿈이 들어가면서 '전송/제출'처럼 해석될 위험은 크게 줄어든다.
    """
    pairs = []
    pairs.extend(_vk_pair(_VK_SHIFT)[:1])  # shift down
    pairs.extend(_vk_pair(vk))              # vk down, up
    pairs.extend(_vk_pair(_VK_SHIFT)[1:])   # shift up
    return pairs


def _unicode_pair(code_unit):
    down = _Input(_INPUT_KEYBOARD,
                  _InputUnion(ki=_KeyBdInput(0, code_unit, _KEYEVENTF_UNICODE, 0, _SELF_EVENT_MARKER)))
    up = _Input(_INPUT_KEYBOARD, _InputUnion(
        ki=_KeyBdInput(0, code_unit, _KEYEVENTF_UNICODE | _KEYEVENTF_KEYUP, 0, _SELF_EVENT_MARKER)))
    return [down, up]


def _text_to_pairs(text):
    """텍스트를 SendInput 이벤트로 변환한다.

    - 줄바꿈(\\n)은 Shift+Enter로 보낸다. 순수 유니코드 문자(WM_CHAR)로 보내봤더니
      실제 앱에서 줄바꿈으로 렌더링되지 않는 경우가 있었다(입력창이 WM_CHAR의 개행
      코드를 무시). 진짜 VK_RETURN을 보내되 Shift를 함께 눌러, 카카오톡/슬랙/팀즈/
      Notion 등 대부분의 채팅·문서 앱의 "Enter=전송, Shift+Enter=줄바꿈" 관례를 타고
      안전하게 줄바꿈만 들어가게 한다. 일반 멀티라인 텍스트 상자는 Shift 여부와
      무관하게 Enter를 줄바꿈으로 처리하므로 이 경우도 문제없다.
    - 탭은 여전히 유니코드 문자로 보낸다(Shift+Tab은 "이전 컨트롤로 포커스 이동"이라는
      반대 의미로 널리 쓰여 더 위험하다).
    - 그 외 문자는 UTF-16 코드유닛 단위의 유니코드 키 이벤트로 보낸다.
    """
    pairs = []
    for ch in text:
        if ch == "\n":
            pairs.extend(_shift_combo_pair(_VK_RETURN))
        else:
            units = ch.encode("utf-16-le")
            for i in range(0, len(units), 2):
                code_unit = units[i] | (units[i + 1] << 8)
                pairs.extend(_unicode_pair(code_unit))
    return pairs


def any_modifier_physically_down():
    """Shift/Ctrl/Alt/Win 중 하나라도 물리적으로 눌려 있는지 확인한다.

    확장 도중 SendInput으로 보내는 백스페이스/커서이동이 사용자가 실제로 누르고 있는
    수정키와 결합되면(Shift+Backspace, Shift+Left 로 선택 등) 의도치 않은 동작이 될 수
    있다. 과거에는 강제로 keyup을 주입해 이를 막으려 했지만, 그러면 물리적으로는 계속
    눌려 있는데 논리적으로는 뗀 것처럼 되어 이후 입력이 잘못 처리되는 부작용이 있었다.

    약어 자체가 Shift가 필요한 문자로 끝나는 경우(예: '.>>'의 '>'), 매칭되는 바로 그
    순간에는 물리적으로 Shift가 눌려 있는 게 사실상 당연하다. `_wait_for_modifiers_
    released()`가 이를 기다려주는데, "다른 키를 실제로 눌렀는지"(generation 변경)로
    판단해 그만두므로, 사용자가 다른 키를 계속 치거나 클릭을 하면 즉시 취소되고, 그냥
    Shift만 오래 붙들고 있는 것뿐이면 얼마가 걸리든(안전판 시간 전까지는) 기다려준다.
    """
    return any(user32.GetAsyncKeyState(vk) & 0x8000 for vk in
               (_VK_SHIFT, _VK_CONTROL, _VK_MENU, _VK_LWIN, _VK_RWIN))


_STAGE_GAP = 0.015  # 단계 사이 지연(초). 사람 눈에는 안 보이지만, 처리가 느린(웹 기반
                     # 입력창 등) 대상이 앞 단계를 반영할 시간을 벌어준다.

_BACKSPACE_STEP_GAP = 0.02  # 백스페이스 하나하나 사이 지연(초).
                             # 예전에는 backspace_count개의 백스페이스를 전부 하나의
                             # SendInput 배열로 한꺼번에 보냈다. 마크다운 실시간 서식(H1/
                             # 굵게 등)을 렌더링하는 최신 Windows 11 메모장(리치 텍스트
                             # 편집기, Microsoft.WindowsNotepad)에서 이 방식으로 ';omw'
                             # (4글자) 확장을 반복 시뮬레이션한 결과, 요청한 4개 중 일부만
                             # 실제로 지워지는 현상이 실측으로 재현됐다(동일 조건 20회 중
                             # 18회 실패, 흔한 결과는 정확히 2개만 반영된 ';oOn my way!').
                             # 이 앱이 백스페이스를 비동기로 처리하면서 한 배치 안에 몰려
                             # 들어온 이벤트 중 일부를 반영하지 못하는 것으로 보인다.
                             # 백스페이스를 한 번에 하나씩(별도 SendInput 호출)으로 나누고
                             # 사이에 이 지연을 두자 같은 20회 시나리오가 40/40 성공으로
                             # 바뀌었다(0.005초는 부족했고 0.02초에서 안정적이었다). 순수
                             # Tkinter Entry나 백스페이스가 없는 팔레트 직접삽입에서는
                             # 애초에 이 경로 자체가 문제 없이 동작했으므로(별도 회귀
                             # 확인됨), 이 지연은 실질적으로 새 리치 텍스트 편집기와의
                             # 호환성만 넓혀줄 뿐 기존 대상에는 총 지연 몇십 ms 추가 외에
                             # 영향이 없다.


def build_expansion_stages(backspace_count, text, cursor_back_count):
    """확장에 필요한 입력을 백스페이스 하나씩 → [텍스트] → [커서이동] 단계로 나눠 만든다.

    반환값은 (stages, gaps) — stages[i]를 보낸 뒤 gaps[i]만큼 쉬고 나서 stages[i+1]을
    보낸다(마지막 단계 뒤의 gaps 값은 사용되지 않는다).

    예전에는 [백스페이스 전체] → [텍스트] → [커서이동] 세 단계로만 나눠, 같은 단계
    안의 이벤트는 전부 하나의 SendInput 배열로 한꺼번에 보냈다. 처리 속도가 느린
    대상(예: 자바스크립트 기반 채팅/입력창)에서는 그렇게 한꺼번에 보내면 백스페이스로
    인한 삭제가 반영되기도 전에 새 텍스트가 밀려 들어와, 약어가 지워지지 않고 그대로
    남는 문제가 있었다. 단계를 나누고 사이에 짧은 지연을 두면 각 단계가 반영될 시간을
    벌 수 있다. 백스페이스는 한 걸음 더 나아가 하나씩 개별 단계로 쪼갠다 — 이유는
    `_BACKSPACE_STEP_GAP` 설명 참고.
    """
    stages = []
    gaps = []
    for _ in range(backspace_count):
        stages.append(_vk_pair(_VK_BACK))
        gaps.append(_BACKSPACE_STEP_GAP)
    text_inputs = _text_to_pairs(text)
    if text_inputs:
        stages.append(text_inputs)
        gaps.append(_STAGE_GAP)
    cursor_inputs = []
    for _ in range(cursor_back_count):
        cursor_inputs.extend(_vk_pair(_VK_LEFT))
    if cursor_inputs:
        stages.append(cursor_inputs)
        gaps.append(_STAGE_GAP)
    return stages, gaps


def send_input_batch(inputs):
    """하나의 SendInput 호출로 배치를 전송. 반환값(성공적으로 삽입된 개수)을 그대로 돌려준다."""
    if not inputs:
        return 0
    arr = (_Input * len(inputs))(*inputs)
    return user32.SendInput(len(inputs), arr, ctypes.sizeof(_Input))


def is_native_ime_composing(hwnd):
    """대상 창(hwnd)에 지금 실제로 미확정 IME 조합 문자열이 있는지 확인.

    반드시 대상 창이 속한 스레드의 키보드 레이아웃을 조회해야 한다 — 우리 자신(후크)
    스레드의 레이아웃을 조회하면 항상 우리 프로세스의 레이아웃(보통 영어)만 보게 되어
    대상이 실제로 한글 IME여도 놓치게 된다.

    중요: `ImmGetConversionStatus`의 IME_CMODE_NATIVE 비트는 "IME가 한글 입력
    모드로 켜져 있는지"를 뜻할 뿐, "지금 조합 중인 글자가 있는지"와는 다르다. 한/영
    전환을 한글로 켜두기만 하고 아직 아무것도 조합하지 않은 상태에서도 저 비트는
    True이므로, 그것만으로 판단하면 실제로는 안전한 순간에도 확장을 막아버린다.
    확장이 위험해지는 진짜 조건은 "지금 화면에 아직 확정되지 않은 조합 문자열이
    떠 있는가"이므로, `ImmGetCompositionStringW(GCS_COMPSTR)`로 그 문자열의
    길이를 직접 확인한다(0이면 조합 중인 문자열 없음).

    한글 Windows에서는 시스템 기본 입력 레이아웃 자체가 IME(한글)라서 `ImmIsIME(hkl)`는
    영어로 타이핑 중이어도 대부분 True가 나온다. 그리고 Windows 8 이후 대부분의 앱
    (터미널, 크롬/엣지, 워드, 최신 UWP 앱 등)은 TSF를 쓰고 레거시 IMM32 컨텍스트를
    아예 만들지 않으므로 `ImmGetContext`가 거의 항상 NULL을 반환한다 — 이는 "조합
    중인지 알 수 없는 위험한 상태"가 아니라 그냥 "이 API로는 확인이 안 되는 정상적인
    흔한 상황"이다. 여기서 안전을 위해 무조건 차단(fail-closed)하면 한글 Windows에서
    사실상 모든 확장이 막혀버린다(실사용 환경에서 확인된 문제). 그래서 컨텍스트를
    아예 못 구한 경우는 "판단 불가 → 막지 않음"으로 처리하고, 실제로 컨텍스트는
    얻었는데 조회 자체가 실패한 경우(진짜 이례적인 API 오류)만 안전하게 조합 중으로
    간주한다. 이 검사가 못 잡는 경우는 여전히 있을 수 있으므로(특히 TSF 전용 앱의
    조합 상태), 약어를 기호로 시작하는 습관(README 참고)이 1차 안전장치다.
    """
    try:
        pid = ctypes.c_ulong()
        target_thread_id = user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        if not target_thread_id:
            return True  # 대상 스레드를 알 수 없음(API 오류) → 안전을 위해 조합 중으로 간주
        hkl = user32.GetKeyboardLayout(target_thread_id)
        if not hkl:
            return True  # 레이아웃을 못 구함(API 오류) → 안전을 위해 조합 중으로 간주
        if not imm32.ImmIsIME(hkl):
            return False
        himc = imm32.ImmGetContext(hwnd)
        if not himc:
            # 흔한 경우(TSF 기반 최신 앱): 이 API로는 조합 상태를 확인할 수 없을 뿐,
            # 위험 신호가 아니다. 여기서 막으면 한글 Windows에서 기능이 통째로
            # 죽으므로 차단하지 않는다.
            return False
        try:
            result = imm32.ImmGetCompositionStringW(himc, _GCS_COMPSTR, None, 0)
            if result < 0:
                return True  # 컨텍스트는 있는데 조회 자체가 실패 → 안전을 위해 조합 중으로 간주
            return result > 0  # 조합 문자열 길이(바이트) > 0 → 실제로 조합 중
        finally:
            imm32.ImmReleaseContext(hwnd, himc)
    except OSError:
        return True  # API 호출 자체가 실패 → 안전을 위해 조합 중으로 간주


def get_target_context():
    """현재 입력이 향하는 대상의 지문(foreground 창 + 포커스 컨트롤).

    이 값이 확장 준비 시작 시점과 달라졌다면 사용자가 다른 곳을 클릭했거나 포커스가
    옮겨간 것이므로 확장을 취소해야 한다 (같은 최상위 창 안에서의 포커스 이동도 감지).
    """
    hwnd = user32.GetForegroundWindow()
    info = _GUIThreadInfo()
    info.cbSize = ctypes.sizeof(_GUIThreadInfo)
    focused = None
    if user32.GetGUIThreadInfo(0, ctypes.byref(info)):
        focused = info.hwndFocus or info.hwndCaret
    return (hwnd, focused)


# ---------------------------------------------------------------------------
# 자체 이벤트(SendInput) vs 실제 물리 입력 구분용 보조 저수준 후크
# ---------------------------------------------------------------------------
# `keyboard` 라이브러리는 등록한 콜백을 전용 처리 스레드 하나가 큐를 비우며 순서대로
# 호출한다. 그 콜백(우리 _on_event) 안에서 확장 전송을 위해 sleep 하면, 그 사이에
# 실제로 눌린 키는 큐에 쌓이기만 할 뿐 처리되지 못해 "지금 물리 입력이 있었다"는
# 사실을 실시간으로 알 수 없다. (그래서 실제 SendInput 전송은 별도 스레드에서 한다.)
# 또한 `keyboard` 라이브러리는 원시 이벤트의 dwExtraInfo를 우리 콜백에 넘겨주지
# 않으므로, "지금 이 키 이벤트가 우리 자신이 SendInput으로 보낸 것인지"를 그
# 콜백만으로는 구분할 수 없다. (이전에는 "앞으로 우리가 보낼 것으로 예상되는 이벤트
# 개수"를 세는 방식으로 대신했지만, 여러 단계 몫의 예산을 한꺼번에 미리 잡아두면
# 그 사이에 도착한 실제 물리 입력이 미래 단계 몫의 예산을 조용히 먹어버려 감지를
# 놓치는 결함이 있었다.)
#
# 이 마커와 다른 값(보통 0)을 가진 키 이벤트는 확실히 우리가 보낸 게 아닌 실제
# 물리 입력이다. (마커 자체의 정의는 위쪽 `_SELF_EVENT_MARKER`에 있다.)

_WH_KEYBOARD_LL = 13
_HC_ACTION = 0
_WM_KEYDOWN = 0x0100
_WM_SYSKEYDOWN = 0x0104
_WM_KEYUP = 0x0101
_WM_SYSKEYUP = 0x0105
_WM_QUIT = 0x0012

_LRESULT = ctypes.c_ssize_t  # LRESULT는 포인터 크기 — x64에서 c_int로 받으면 잘린다.


class _KBDLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = [
        ("vkCode", ctypes.c_ulong),
        ("scanCode", ctypes.c_ulong),
        ("flags", ctypes.c_ulong),
        ("time", ctypes.c_ulong),
        ("dwExtraInfo", _ULONG_PTR),
    ]


# 실제 네이티브 콜백 시그니처는 LRESULT CALLBACK(int nCode, WPARAM wParam, LPARAM lParam).
# lParam은 여기서 정수(LPARAM)로 받아 콜백 안에서 KBDLLHOOKSTRUCT*로 cast한다 —
# 인자 타입에 곧바로 POINTER(...)를 선언하면 인자 개수/타입이 실제 ABI와 어긋난다.
_LowLevelKeyboardProc = ctypes.WINFUNCTYPE(
    _LRESULT, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

_kernel32 = ctypes.windll.kernel32
_kernel32.GetModuleHandleW.restype = wintypes.HMODULE
_kernel32.GetCurrentThreadId.restype = wintypes.DWORD
user32.SetWindowsHookExW.argtypes = [ctypes.c_int, _LowLevelKeyboardProc, wintypes.HINSTANCE, wintypes.DWORD]
user32.SetWindowsHookExW.restype = wintypes.HHOOK
user32.CallNextHookEx.argtypes = [wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM]
user32.CallNextHookEx.restype = _LRESULT
user32.UnhookWindowsHookEx.argtypes = [wintypes.HHOOK]
user32.UnhookWindowsHookEx.restype = wintypes.BOOL
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND, ctypes.c_uint, ctypes.c_uint]
user32.GetMessageW.restype = wintypes.BOOL
user32.PostThreadMessageW.argtypes = [wintypes.DWORD, ctypes.c_uint, wintypes.WPARAM, wintypes.LPARAM]
user32.PostThreadMessageW.restype = wintypes.BOOL


class SelfEventMonitor:
    """실제 물리 키 이벤트(다운/업)가 발생할 때마다 콜백을 호출하는 전용 저수준 후크.

    우리 자신의 SendInput 이벤트(dwExtraInfo == _SELF_EVENT_MARKER)는 무시하고,
    그 외의 모든 키 이벤트만 물리 입력으로 보고 콜백(vkCode, is_down)을 부른다.
    이 후크는 자기만의 스레드에서 Windows 메시지 펌프를 돌며 살아있어야 하므로
    전용 스레드를 쓴다.

    키 업(up) 이벤트까지 알려주는 이유: 호출자(Engine)가 "이 vk가 이미 눌려있던
    키인지"를 직접 추적해야, 키를 오래 눌러서 생기는 OS 자동반복(auto-repeat)
    키다운과 실제 새로 누른 키를 구분할 수 있다(자세한 이유는 Engine._on_physical_key
    참고).

    이 후크가 죽으면(설치 실패 또는 스레드 종료) 확장 도중의 물리 입력 감지가
    통째로 사라져 v1.0.8의 텍스트 손상 경쟁을 재현할 수 있다. 그래서 start()는
    설치 성공 여부를 bool로 반드시 알려주고, is_healthy()로 언제든 재확인할 수
    있게 한다 — 호출자는 실패/불건전 상태를 fail-closed로 처리해야 한다.
    """

    def __init__(self, on_physical_key):
        self._on_physical_key = on_physical_key
        self._thread = None
        self._thread_id = None
        self._proc = None  # GC로 콜백이 회수되지 않도록 참조를 계속 들고 있어야 함
        self._hook_handle = None
        self._ready = threading.Event()

    def start(self, timeout=2.0):
        if self._thread is not None:
            return self.is_healthy()
        self._ready.clear()
        self._hook_handle = None
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout=timeout):
            # 설치 시도 자체가 타임아웃 안에 끝나지 않음 — 성공을 보장할 수 없으므로
            # 실패로 취급한다. 스레드는 이후에도 계속 시도할 수 있으니 굳이 죽이지
            # 않고, 호출자(Engine)가 fail-closed로 처리하도록 False만 반환한다.
            return False
        return self.is_healthy()

    def is_healthy(self):
        """설치가 성공했고 감시 스레드가 지금도 살아있는지 확인."""
        return (self._thread is not None
                and self._thread.is_alive()
                and bool(self._hook_handle))

    def stop(self):
        if self._thread is None:
            return
        if self._thread_id:
            user32.PostThreadMessageW(self._thread_id, _WM_QUIT, 0, 0)
        self._thread.join(timeout=1.0)
        self._thread = None
        self._thread_id = None
        self._hook_handle = None

    def _run(self):
        _KEY_EVENTS = (_WM_KEYDOWN, _WM_SYSKEYDOWN, _WM_KEYUP, _WM_SYSKEYUP)
        _DOWN_EVENTS = (_WM_KEYDOWN, _WM_SYSKEYDOWN)

        def hook_proc(nCode, wParam, lParam):
            if nCode == _HC_ACTION and wParam in _KEY_EVENTS:
                info = ctypes.cast(lParam, ctypes.POINTER(_KBDLLHOOKSTRUCT)).contents
                if info.dwExtraInfo != _SELF_EVENT_MARKER:
                    try:
                        self._on_physical_key(info.vkCode, wParam in _DOWN_EVENTS)
                    except Exception:
                        traceback.print_exc()
            return user32.CallNextHookEx(self._hook_handle, nCode, wParam, lParam)

        self._proc = _LowLevelKeyboardProc(hook_proc)
        self._thread_id = _kernel32.GetCurrentThreadId()
        module_handle = _kernel32.GetModuleHandleW(None)
        ctypes.set_last_error(0)
        hook_handle = user32.SetWindowsHookExW(_WH_KEYBOARD_LL, self._proc, module_handle, 0)
        self._hook_handle = hook_handle
        if not hook_handle:
            print(f"[engine] 보조 키보드 후크 설치 실패(GetLastError={ctypes.get_last_error()})")
            self._ready.set()
            return
        self._ready.set()
        try:
            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                pass
        finally:
            user32.UnhookWindowsHookEx(hook_handle)
            self._hook_handle = None


class Engine:
    def __init__(self, store, on_expand=None):
        self.store = store
        self.on_expand = on_expand  # 확장 발생 시 콜백(abbr, expanded_text) — HUD 토스트 등에 사용
        self.buffer = ""
        self._buffer_counts = []    # buffer와 길이가 항상 같음. buffer[i]가 실제로
                                     # 몇 번의 물리 keydown(자동반복 포함)에 대응하는지.
                                     # OS 자동반복으로 같은 문자가 중복으로 buffer에
                                     # 들어가 접미사 일치가 깨지는 문제를 막기 위해,
                                     # 반복 keydown은 새 문자를 추가하지 않고 이 카운트만
                                     # 올린다(_feed 참고) — 대신 확장 시 백스페이스
                                     # 개수는 반드시 이 실제 카운트 합으로 계산해야 한다.
                                     # 그러지 않으면 반복으로 실제 문서에 더 들어간
                                     # 글자가 지워지지 않고 그대로 남는다(_try_expand,
                                     # _expand 참고).
        self._expanding = False      # 자기 자신이 만든 이벤트 무시용 플래그
        self._shift = False
        self._ctrl = False
        self._alt = False
        self._hooked = False
        self._lock = threading.RLock()
        self._last_context = (None, None)  # (foreground_hwnd, focused_hwnd)
        self._generation = 0                # 클릭/포커스변경/물리입력감지/중지 시마다 증가
        self._physical_down_vks = set()     # 지금 실제로 눌려있는 물리 키(vkCode) 집합
                                             # (SelfEventMonitor 전용, 확장 도중 실제
                                             # 인터럽트 감지용 — 아래 _down_scan_codes와
                                             # 목적이 다르다)
        self._down_scan_codes = set()       # 지금 실제로 눌려있는 키의 scan_code 집합.
                                             # `keyboard` 라이브러리 이벤트 스트림 자체에서
                                             # (같은 스레드/순서로) 추적하므로 자동반복
                                             # keydown을 buffer 피드 시점에 안전하게 걸러낼
                                             # 수 있다. SelfEventMonitor의 vkCode 집합과는
                                             # 별도 후크·다른 스레드 타이밍이라 그대로
                                             # 재사용할 수 없어 따로 둔다.
        self._physical_monitor = SelfEventMonitor(self._on_physical_key)
        self._watchdog_timer = None  # 보조 물리입력 감시 후크를 주기적으로 재확인하는 타이머

    # ---------- 후크 등록/해제 ----------
    def start(self):
        """모든 후크를 하나의 트랜잭션으로 설치한다.

        보조 물리입력 감시 후크(SelfEventMonitor) 없이는 확장 도중 실제 타이핑을
        감지할 방법이 없어 v1.0.8의 텍스트 손상 경쟁이 재현될 수 있으므로, 이
        후크의 설치를 필수 조건으로 취급한다. 중간에 어느 하나라도 실패하면 그
        전에 이미 설치된 후크를 역순으로 되돌리고 self._hooked를 True로 두지
        않는다 — 그래야 재시도 시 중복 후크가 남지 않는다.

        반환값: 전부 성공하면 True, 하나라도 실패해 롤백했으면 False.
        """
        if self._hooked:
            return True
        installed = []
        try:
            if not self._physical_monitor.start():
                # 앱 시작 시점의 일시적 타이밍 문제(다른 프로세스와의 후크 설치 경합 등)일
                # 수 있으므로, 완전히 포기하기 전에 한 번 더 시도한다.
                print("[engine] 보조 물리입력 감시 후크 설치 실패, 재시도합니다.")
                if not self._physical_monitor.start():
                    raise RuntimeError("보조 물리입력 감시 후크를 설치하지 못했습니다.")
            installed.append("physical_monitor")

            keyboard.hook(self._on_event)
            installed.append("keyboard")

            mouse.hook(self._on_mouse_event)
            installed.append("mouse")

            self._hooked = True
            self._start_watchdog()
            return True
        except Exception as exc:
            self._rollback_hooks(installed)
            self._hooked = False
            traceback.print_exc()
            user32.MessageBoxW(
                0,
                "키보드/마우스 후크를 설치하지 못해 텍스트 대치 기능을 시작할 수 "
                f"없습니다.\n({exc})\n\n"
                "다른 보안 소프트웨어가 저수준 입력 후크를 차단하고 있는지 확인해 "
                "주세요.",
                "Brevia", 0x10)  # MB_ICONERROR
            return False

    def _rollback_hooks(self, installed):
        """부분적으로 설치된 후크들을 설치 역순으로 제거한다."""
        for name in reversed(installed):
            try:
                if name == "mouse":
                    mouse.unhook(self._on_mouse_event)
                elif name == "keyboard":
                    keyboard.unhook(self._on_event)
                elif name == "physical_monitor":
                    self._physical_monitor.stop()
            except Exception:
                traceback.print_exc()

    def stop(self):
        if self._watchdog_timer:
            self._watchdog_timer.cancel()
            self._watchdog_timer = None
        if self._hooked:
            keyboard.unhook(self._on_event)
            mouse.unhook(self._on_mouse_event)
            self._physical_monitor.stop()
            self._hooked = False
        with self._lock:
            self._generation += 1
            self._shift = self._ctrl = self._alt = False
            self.buffer = ""
            self._buffer_counts = []

    def insert_text(self, abbr, text):
        """커맨드 팔레트 등, 실제로 약어를 타이핑하지 않고 직접 골라서 삽입할 때
        쓰는 공개 진입점. 지울 게 없다는 점(backspace 0개, trigger_vk 없음)만
        다를 뿐 `_expand()`의 나머지 안전장치(수정키 대기, IME 조합 확인, 포커스/
        중단 감지, on_expand 콜백)를 전부 그대로 재사용한다 — 별도로 구현하면
        이 안전장치들을 두 곳에서 따로 유지보수해야 하는 위험이 생긴다.

        호출 시점에 실제로 포커스된 곳이 삽입 대상이 된다 — 팔레트 창 자체가
        아니라 사용자가 원래 작업 중이던 창에 포커스를 되돌려놓은 뒤 불러야 한다.
        """
        self._expand(abbr, text, delimiter=None, abbr_real_count=0, delim_real_count=0, trigger_vk=0)

    # ---------- 워치독: 보조 물리입력 감시 후크 상태를 주기적으로 재확인/복구 ----------
    def _start_watchdog(self):
        self._watchdog_timer = threading.Timer(WATCHDOG_INTERVAL, self._watchdog_tick)
        self._watchdog_timer.daemon = True
        self._watchdog_timer.start()

    def _watchdog_tick(self):
        """SelfEventMonitor가 Windows에 의해 조용히 제거되는 경우(GC 지연, 절전모드
        복귀, 백신/보안 소프트웨어 간섭 등으로 저수준 후크 콜백이 OS 타임아웃을
        넘기면 실제로 발생한다)를 사용자가 확장을 시도하기 전에 미리 감지해
        복구한다. 이 감시가 없으면 다음 확장 시도 때가 돼서야 문제를 발견하고,
        그마저도 재시도 없이 곧장 기능을 꺼버려 '가끔씩 작동이 안 된다'는 증상으로
        이어진다."""
        if not self._hooked:
            return
        if not self._physical_monitor.is_healthy():
            healed = self._physical_monitor.start()
            print(f"[engine] 워치독: 보조 물리입력 감시 후크 {'복구됨' if healed else '복구 실패 — 다음 확장 시도 시 재시도'}")
        self._start_watchdog()

    # ---------- 마우스 이벤트 처리 ----------
    def _on_mouse_event(self, event):
        """마우스 버튼을 누르면(같은 창 안에서 다른 위치를 클릭한 경우 포함) 버퍼를 리셋.

        진행 중인 확장이 있다면 generation을 올려 취소 대상으로 표시한다.
        """
        if isinstance(event, mouse.ButtonEvent) and event.event_type == mouse.DOWN:
            with self._lock:
                self.buffer = ""
                self._buffer_counts = []
                self._generation += 1

    def _on_physical_key(self, vk, is_down):
        """보조 저수준 후크(SelfEventMonitor)가 실제 물리 키 이벤트를 감지할 때마다 호출.

        약어를 매칭시킨 마지막 글자가 "키를 오래 눌러서" OS 자동반복(auto-repeat)을
        일으키면, 그 반복 키다운은 이 후크에도 그대로 잡힌다. 사용자가 아직 그 키를
        떼지도 않았는데 "새로 뭔가를 입력했다"고 오판해서 확장을 취소해버리면, 느리게
        (키를 길게 눌러 타이핑) 입력할 때 약어가 자꾸 확장되지 않는 문제가 생긴다
        (실사용 환경에서 확인됨). 그래서 "이미 눌려 있던 키의 반복 다운"과 "새로 누른
        키"를 vkCode 단위로 구분한다 — 이미 눌려 있던 키의 반복이면 조용히 무시하고,
        정말 다른 키가 새로 눌렸을 때만 확장을 취소 대상으로 표시한다. 눌림 상태
        추적(self._physical_down_vks) 자체는 확장 여부와 무관하게 항상 정확히
        유지해야 하므로 락 밖에서 먼저 판단하지 않고, 매번 락을 잡고 갱신한다.
        """
        with self._lock:
            if is_down:
                already_down = vk in self._physical_down_vks
                self._physical_down_vks.add(vk)
                if self._expanding and not already_down:
                    self._generation += 1
            else:
                self._physical_down_vks.discard(vk)

    # ---------- 키보드 이벤트 처리 ----------
    def _on_event(self, event):
        name = event.name
        if name is None:
            return

        # 수정키 상태는 _expanding/enabled 여부와 무관하게 항상 추적한다.
        # (확장 도중 눌린 Shift-up을 놓치면 이후 입력이 계속 대문자로 처리되는 등
        #  수정키 상태가 영구히 꼬이는 문제가 생긴다.)
        if name in _SHIFT_NAMES:
            self._shift = (event.event_type == "down")
            return
        if name in _CTRL_NAMES:
            self._ctrl = (event.event_type == "down")
            return
        if name in _ALT_NAMES:
            self._alt = (event.event_type == "down")
            return

        # 이 키가 "이미 눌려있던 키의 OS 자동반복 keydown"인지 scan_code로 판단한다.
        # _expanding/enabled 여부와 무관하게 항상 정확히 추적해야 하므로(그래야 나중에
        # 다시 활성화됐을 때도 눌림 상태가 맞다) 아래 이른 반환들보다 먼저 처리한다.
        # scan_code가 0/None인 경우(일부 합성/특수 이벤트)는 서로 다른 키가 같은 값을
        # 공유할 수 있어 반복 판정에 쓰지 않는다(안전하게 "반복 아님"으로 취급).
        scan = event.scan_code
        is_repeat = False
        if event.event_type == "down":
            if scan:
                is_repeat = scan in self._down_scan_codes
                self._down_scan_codes.add(scan)
        else:
            if scan:
                self._down_scan_codes.discard(scan)

        if self._expanding:
            return

        if not self.store.settings.get("enabled", True):
            return

        if event.event_type != "down":
            return

        # 포커스 컨텍스트(최상위 창 + 포커스된 컨트롤)가 바뀌었으면 버퍼 리셋.
        # 같은 최상위 창 안에서 F6 등으로 다른 컨트롤(예: 브라우저 주소창)로 옮겨가는
        # 경우까지 감지한다.
        context = get_target_context()
        with self._lock:
            if context != self._last_context:
                self.buffer = ""
                self._buffer_counts = []
                self._generation += 1
            self._last_context = context

        # Ctrl/Alt 조합은 단축키 → 버퍼 리셋
        if self._ctrl or self._alt:
            with self._lock:
                self.buffer = ""
                self._buffer_counts = []
            return

        if name == "backspace":
            # 백스페이스는 반복 keydown이라도 실제로 매번 한 글자씩 지운다 — 다른
            # 문자 키의 반복과 달리 여기서는 무시하면 buffer가 실제 문서보다 더
            # 남게 된다.
            with self._lock:
                self.buffer = self.buffer[:-1]
                if self._buffer_counts:
                    self._buffer_counts.pop()
            return

        # 이 키의 vk를 미리 알아둔다 — 이번 keydown이 확장을 트리거하는 경우, _expand()가
        # SelfEventMonitor의 물리 눌림 집합에 이 vk를 미리 등록해 자기 자신의 keydown을
        # "새로 눌린 다른 키"로 오인해 확장을 스스로 취소하는 경쟁을 막는 데 쓴다.
        trigger_vk = _vk_for_scan(scan) if scan else 0

        if name == "space":
            self._feed(" ", is_repeat, trigger_vk)
            return

        if len(name) == 1:
            ch = name
            if self._shift:
                ch = SHIFT_MAP.get(ch, ch.upper())
            self._feed(ch, is_repeat, trigger_vk)
            return

        # 위에서 처리되지 않은 모든 키(F1~F24, Windows 키, 메뉴 키, CapsLock, 방향키,
        # Enter, Tab, 브라우저/미디어 키, 알 수 없는 이벤트 이름 등)는 안전하게 버퍼를
        # 리셋한다. 화이트리스트 방식(특정 키만 리셋) 대신 화이트리스트의 반대(인식
        # 못하면 리셋)를 적용해, 새로 추가되는 키/입력 장치에도 안전하게 대응한다.
        # Enter/Tab은 delimiter 모드 트리거로도 쓰지 않는다 — 우리 후크가 반응하기 전에
        # 그 키의 원래 동작(폼 제출/메시지 전송/포커스 이동)이 대상 앱에서 이미 일어났을
        # 수 있고, 그런 동작은 백스페이스로 되돌릴 수 없기 때문이다.
        with self._lock:
            self.buffer = ""
            self._buffer_counts = []

    def _feed(self, ch, is_repeat=False, trigger_vk=0):
        """버퍼에 문자 추가 후 매칭 시도. 버퍼 길이는 등록된 약어 중 가장 긴 것에 맞춰 조정.

        is_repeat=True(같은 키가 눌린 채로 생긴 OS 자동반복)면 새 논리 문자를 buffer에
        추가하지 않고, 마지막 문자에 대응하는 실제 keydown 횟수(_buffer_counts[-1])만
        올린다. 그러지 않으면 약어 중간 글자가 중복으로 buffer에 들어가 정확한 접미사
        일치가 깨져 확장이 조용히 실행되지 않는다 — 키를 오래 눌러 타이핑하는(느리게/
        꾹 눌러 입력하는) 사용자에게서 실사용 환경에서 확인된 문제다. 다만 그 반복
        keydown도 실제 문서에는 그대로 한 글자 더 입력되므로, 이 실제 횟수는 나중에
        확장 시 지워야 할 백스페이스 개수 계산(_try_expand, _expand)에 반드시 반영해야
        한다 — 그래서 무시하지 않고 카운트로만 흡수한다.
        """
        mapping = self.store.get_map()
        max_abbr_len = max((len(a) for a in mapping), default=0)
        cap = max(MIN_BUFFER, max_abbr_len + 1)
        with self._lock:
            if is_repeat and self._buffer_counts:
                self._buffer_counts[-1] += 1
            else:
                self.buffer += ch
                self._buffer_counts.append(1)
                if len(self.buffer) > cap:
                    self.buffer = self.buffer[-cap:]
                    self._buffer_counts = self._buffer_counts[-cap:]

        mode = self.store.settings.get("trigger_mode", "instant")
        if mode == "delimiter":
            if ch in DELIMITERS:
                self._try_expand(mapping, delimiter=ch, trigger_vk=trigger_vk)
        else:  # instant
            self._try_expand(mapping, delimiter=None, trigger_vk=trigger_vk)

    def _try_expand(self, mapping, delimiter, trigger_vk=0):
        """버퍼 끝에서 일치하는 약어를 찾아 확장."""
        if not mapping:
            return

        match_case = self.store.settings.get("match_case", True)
        with self._lock:
            buf = self.buffer
            counts = list(self._buffer_counts)
        # delimiter 모드: 구분자를 제외한 부분에서 매칭. 구분자 자신의 실제 keydown
        # 횟수(반복될 수도 있음)는 따로 떼어 기억해둔다 — 백스페이스 개수 계산에 필요.
        delim_real_count = 0
        if delimiter is not None and buf.endswith(delimiter):
            buf = buf[:-1]
            delim_real_count = counts.pop() if counts else 1

        if match_case:
            best = self._longest_suffix_match(buf, mapping.keys())
        else:
            # 대소문자 무시 모드: 정확한 대소문자 일치를 최우선으로 하고,
            # 그런 일치가 없을 때만 casefold(대소문자 폴드) 일치로 대체한다.
            exact = self._longest_suffix_match(buf, mapping.keys())
            if exact is not None:
                best = exact
            else:
                cmp_buf = buf.casefold()
                folded_keys = {a.casefold(): a for a in mapping}
                best_folded = self._longest_suffix_match(cmp_buf, folded_keys.keys())
                best = folded_keys.get(best_folded) if best_folded is not None else None

        if best is None:
            return
        # 약어의 논리 글자 수(len(best))가 아니라, 그 글자들에 대응하는 실제 keydown
        # 횟수의 합을 지워야 한다 — OS 자동반복으로 buffer에는 안 남았지만 실제
        # 문서에는 들어간 중복 글자가 있을 수 있기 때문이다(_feed 참고).
        abbr_real_count = sum(counts[-len(best):]) if counts else len(best)
        self._expand(best, mapping[best], delimiter, abbr_real_count, delim_real_count, trigger_vk)

    def _wait_for_modifiers_released(self, gen_at_start, timeout=5.0, interval=0.005):
        """Shift/Ctrl/Alt/Win이 물리적으로 눌려 있으면 풀릴 때까지 기다린다.

        약어 자체가 Shift가 필요한 문자로 끝나는 경우(예: '.>>'의 '>'), 매칭되는 바로
        그 순간에는 Shift가 눌려 있는 게 당연하다. 여기서 풀릴 때까지 기다렸다가
        진행하면 뒤따르는 백스페이스/커서이동이 Shift+Backspace, Shift+Left(선택) 등으로
        해석되는 사고를 막을 수 있다.

        예전에는 고정된 타임아웃(120ms → 400ms로 늘렸었음) 안에 안 풀리면 이번 확장을
        조용히 포기했다. 하지만 느리게/신중하게 타이핑하는 사용자는 Shift를 뗄 때까지
        400ms보다 훨씬 오래 걸리는 경우가 실사용 환경에서 확인됐다 — 특히 특수문자로
        끝나는 약어일수록 이 문제에 더 취약했다(일반 문자 약어는 이 대기 자체를 거치지
        않기 때문). 그래서 고정 시간 대신, 정말 "다른 입력이 실제로 있었는지"
        (generation 변경)로 판단한다: 사용자가 그저 그 확장을 마치려고 Shift를 오래
        붙들고 있는 것뿐이라면 얼마나 걸리든 기다려주고, 실제로 다른 키를 새로
        누르거나 확장이 다른 이유로 취소된 순간에만 즉시 그만둔다. timeout(기본 5초)은
        하드웨어/드라이버 이상으로 GetAsyncKeyState가 영구히 눌림 상태를 보고하는 것
        같은 극단적 상황에 대한 안전판일 뿐이다.
        """
        deadline = time.monotonic() + timeout
        while any_modifier_physically_down():
            if self._generation_changed(gen_at_start):
                return False
            if time.monotonic() >= deadline:
                return False
            time.sleep(interval)
        return True

    @staticmethod
    def _longest_suffix_match(buf, candidates):
        """buf가 끝나는 후보 중 가장 긴 것을 반환 (짧은 약어의 오작동 방지)."""
        best = None
        for cand in candidates:
            if buf.endswith(cand):
                if best is None or len(cand) > len(best):
                    best = cand
        return best

    def _expand(self, abbr, text, delimiter, abbr_real_count, delim_real_count, trigger_vk=0):
        """확장을 준비하고, 실제 단계별 SendInput 전송은 별도 스레드에 맡긴다.

        abbr_real_count/delim_real_count: 각각 약어와 구분자에 대응하는 실제 keydown
        횟수(자동반복 포함, _try_expand가 계산). len(abbr)/1을 그대로 쓰지 않는 이유는
        위 설명 참고 — OS 자동반복으로 buffer에는 중복 없이 남았지만 실제 문서에는
        더 들어간 글자가 있을 수 있어, 그만큼 백스페이스를 더 보내야 하기 때문이다.

        `keyboard` 라이브러리는 등록한 콜백(`_on_event`)을 전용 처리 스레드 하나에서
        큐를 비우며 순서대로 호출한다. 만약 여기서 `time.sleep()`으로 그 스레드
        자체를 멈추면, 그 사이에 실제로 눌린 키는 큐에 쌓이기만 할 뿐 우리 콜백이
        불리지 않아 "지금 막 사용자가 실제로 타이핑했다"는 사실을 실시간으로 알
        방법이 없다 — 단계 사이에 물리 입력이 끼어들어도 감지할 수 없다는 뜻이다.
        그래서 실제 전송(백스페이스 → 텍스트 → 커서이동, 각 단계 사이 지연 포함)은
        `_send_stages_and_finish()`가 별도 스레드에서 수행하고, 이 메서드는 준비만
        마치고 곧바로 반환해 처리 스레드가 이후 실제 키 이벤트를 계속 정상적으로
        처리할 수 있게 한다. 실제 물리 입력 감지는 `SelfEventMonitor`(dwExtraInfo로
        우리 자신의 SendInput 이벤트를 구분하는 전용 후크)가 담당하며, 물리 입력이
        확인되면 즉시 generation을 올려 전송 스레드가 다음 단계를 보내기 전에 그
        변화를 보고 남은 단계를 취소할 수 있다.
        """
        with self._lock:
            if self._expanding:
                return
            self._expanding = True
            gen_at_start = self._generation
            if trigger_vk:
                # 이번 확장을 트리거한 바로 그 keydown을 SelfEventMonitor의 물리
                # 눌림 집합에 미리 등록해둔다. SelfEventMonitor는 `keyboard`
                # 라이브러리와는 별도 스레드에서 같은 물리 이벤트를 독립적으로
                # 관측하므로, 이 keydown에 대한 SelfEventMonitor의 알림이 방금 위에서
                # `_expanding = True`로 세팅된 뒤에 도착하는 경쟁이 실제로 일어날 수
                # 있다 — 그러면 `_on_physical_key`가 "이미 눌려있던 키"가 아니라고
                # 오판해(already_down=False) 자기 자신을 만든 keydown을 새로 눌린
                # 다른 키로 착각해 generation을 올려버리고, 그 직후 실행되는
                # `_wait_for_modifiers_released`가 그 즉시 "다른 입력이 감지됨"으로
                # 판단해 확장을 스스로 취소한다. 약어가 Shift 등 수정키로 끝나
                # 대기 루프가 실제로 도는 경우(예: ';>>')에만 이 경쟁 창이 관측될
                # 만큼 벌어져, 실사용 환경에서 "가끔씩 특수문자 약어만 확장이 안
                # 된다"는 증상으로 나타났다(직접 시뮬레이션으로 재현/확인함). 여기서
                # 미리 등록해두면 나중에 도착하는 SelfEventMonitor의 알림은
                # already_down=True로 보게 되어 조용히 무시된다 — 이는 이미 눌려
                # 있는 키의 반복을 무시하는 기존 로직과 정확히 같은 안전한 처리다.
                self._physical_down_vks.add(trigger_vk)

        if not self._physical_monitor.is_healthy():
            # 보조 물리입력 감시 후크가 죽었거나 설치되지 않았다 — 확장 도중 실제
            # 타이핑을 감지할 방법이 없으므로, 이번 확장을 강행하면 v1.0.8의 텍스트
            # 손상 경쟁이 재현될 수 있다. 다만 이 후크는 Windows가 통보 없이 조용히
            # 내려버리는 경우(GC 지연, 절전모드 복귀 등)가 실사용 환경에서 흔하므로,
            # 곧장 fail-closed 처리하기 전에 재설치를 한 번 시도한다 — 대부분의
            # 경우 이 재설치만으로 즉시 정상화되며, 재시도 없이 매번 기능을 꺼버리면
            # 사용자 입장에서 "가끔씩 작동이 안 된다"는 증상으로 보인다.
            print("[engine] 보조 물리입력 감시 후크가 비정상 상태라 재설치를 시도합니다.")
            if not self._physical_monitor.start():
                self._finish_expand()
                print("[engine] 보조 물리입력 감시 후크 재설치 실패 — 확장을 중단했습니다.")
                self._disable_expansion_with_warning(
                    "물리 입력 감시 기능에 문제가 생겨 대치 기능을 자동으로 껐습니다.\n\n"
                    "다른 보안 소프트웨어가 저수준 입력 후크를 차단했을 수 있습니다. "
                    "프로그램을 재시작한 뒤 문제가 계속되면 관리자에게 문의해 주세요.")
                return
            print("[engine] 보조 물리입력 감시 후크 재설치 성공 — 확장을 계속합니다.")

        try:
            if not self._wait_for_modifiers_released(gen_at_start):
                # 수정키를 계속 누르고 있어 안전하게 이번 확장을 포기했거나(안전판
                # 시간 초과), 기다리는 동안 실제로 다른 입력이 있어 취소됐다.
                print(f"[engine] '{abbr}' 확장 포기: 수정키(Shift/Ctrl/Alt/Win)가 "
                      "떨어지지 않았거나 그 사이 다른 입력이 감지되었습니다.")
                self._finish_expand()
                return

            start_context = get_target_context()
            hwnd = start_context[0]
            if is_native_ime_composing(hwnd):
                # 한글 등 네이티브 IME 조합 중 — 물리 키 개수와 화면 글자 수가 다를 수
                # 있어 백스페이스 개수를 신뢰할 수 없다. 아무것도 지우거나 입력하지
                # 않고 안전하게 취소한다.
                self._finish_expand()
                return

            expanded, cursor_back = self._render(text)

            # 삭제할 글자 수 = 약어에 대응하는 실제 keydown 횟수 (+ delimiter 모드면
            # 구분자의 실제 keydown 횟수)
            backspaces = abbr_real_count
            if delimiter is not None:
                backspaces += delim_real_count
                # 구분자는 확장 뒤에 다시 넣어준다 (사용자가 친 공백 유지)
                expanded_tail = delimiter
            else:
                expanded_tail = ""

            back = cursor_back + len(expanded_tail)
            stages, stage_gaps = build_expansion_stages(backspaces, expanded + expanded_tail, back)

            # 배치를 만드는 동안(렌더링 등) 시간이 걸릴 수 있으므로, 전송 바로 직전에
            # generation과 전체 대상 컨텍스트를 다시 한번 확인한다.
            with self._lock:
                if self._generation != gen_at_start:
                    self._finish_expand()
                    return
                if get_target_context() != start_context:
                    self._generation += 1
                    self._finish_expand()
                    return

            threading.Thread(
                target=self._send_stages_and_finish,
                args=(stages, stage_gaps, gen_at_start, start_context, abbr, expanded),
                daemon=True,
            ).start()
        except Exception:
            traceback.print_exc()
            self._finish_expand()

    def _finish_expand(self):
        """확장 시도가 끝났을 때(성공/취소/실패 모두) 상태를 정리한다.

        수정키 추적 상태는 무조건 False로 되돌리지 않고 실제 물리 상태로 재동기화한다
        — 확장 도중에도 사용자가 Shift/Ctrl/Alt를 계속 누르고 있을 수 있는데, 여기서
        무조건 False로 해버리면 실제로는 눌려 있는데 우리는 안 눌려 있다고 착각해
        바로 다음 키 조합(예: Ctrl+S)을 일반 문자로 잘못 처리할 수 있다.
        """
        with self._lock:
            self.buffer = ""
            self._buffer_counts = []
            self._expanding = False
            self._shift = bool(user32.GetAsyncKeyState(_VK_SHIFT) & 0x8000)
            self._ctrl = bool(user32.GetAsyncKeyState(_VK_CONTROL) & 0x8000)
            self._alt = bool(user32.GetAsyncKeyState(_VK_MENU) & 0x8000)

    def _disable_expansion_with_warning(self, message):
        """추가 오작동을 막기 위해 대치 기능을 끄고 사용자에게 팝업으로 알린다."""
        try:
            self.store.set_setting("enabled", False)
        except OSError:
            pass
        user32.MessageBoxW(0, message, "Brevia", 0x30)  # MB_ICONWARNING

    def _generation_changed(self, gen_at_start):
        with self._lock:
            return self._generation != gen_at_start

    def _send_stages_and_finish(self, stages, stage_gaps, gen_at_start, start_context, abbr, expanded_text):
        """백그라운드 스레드에서 단계별로 전송한다.

        각 단계를 보내기 직전마다 generation과 대상 컨텍스트(foreground 창 +
        포커스 컨트롤)를 다시 확인해, 그 사이(직전 단계~이번 단계) 실제 물리
        입력이나 포커스 변경이 감지됐다면 남은 단계를 보내지 않고 조용히 중단한다.
        컨텍스트 확인과 SendInput 사이에도 물리 입력이 끼어들 수 있으므로(TOCTOU),
        전송 바로 직전에 generation을 한 번 더 확인한다.

        한 단계라도 요청한 이벤트 수보다 적게 전달되면(부분 전송) 그 즉시 멈추고
        이후 단계는 절대 보내지 않는다 — 예를 들어 백스페이스 단계가 일부만
        전달된 상태에서 텍스트/커서이동 단계를 계속 보내면, 약어가 다 지워지지
        않은 채 그 뒤에 새 텍스트가 밀려 들어가 손상이 오히려 악화된다. 부분
        전송은 "중단(interrupted)"과 다르게 취급한다 — 중단은 사용자의 정상적인
        다음 행동이 원인이라 조용히 넘어가지만, 부분 전송은 SendInput 자체가
        실패한 것이라 대치 기능을 꺼서 사용자가 직접 확인하게 해야 한다.
        """
        try:
            for i, stage in enumerate(stages):
                if self._generation_changed(gen_at_start):
                    print("[engine] 확장 도중 실제 입력이 감지되어 남은 단계를 취소했습니다.")
                    return

                if get_target_context() != start_context:
                    with self._lock:
                        self._generation += 1
                    print("[engine] 확장 도중 포커스 변경이 감지되어 남은 단계를 취소했습니다.")
                    return

                if self._generation_changed(gen_at_start):
                    print("[engine] 확장 도중 실제 입력이 감지되어 남은 단계를 취소했습니다.")
                    return

                requested = len(stage)
                ctypes.set_last_error(0)
                sent = send_input_batch(stage)

                if sent != requested:
                    # 이미 화면에 부분적으로만 반영됐을 수 있어 되돌릴 수 없다.
                    # 성공으로 취급하지 않고(on_expand 호출 안 함) 여기서 즉시
                    # 반환해 남은 단계를 보내지 않는다.
                    error_code = ctypes.get_last_error()
                    print(f"[engine] SendInput 일부만 전달됨(단계 {i}): {sent}/{requested} "
                          f"(GetLastError={error_code})")
                    self._disable_expansion_with_warning(
                        "일부 입력만 전달되어 대치 기능을 자동으로 껐습니다.\n"
                        f"(단계 {i}: 요청 {requested}건 중 {sent}건 전달, 오류코드 {error_code})\n\n"
                        "다른 프로그램이 더 높은(예: 관리자) 권한으로 실행 중이면 Windows "
                        "UIPI 정책 때문에 입력이 차단될 수 있습니다 — 이 경우 오류코드가 "
                        "원인을 정확히 알려주지 않을 수 있습니다.\n\n"
                        "방금 입력하던 프로그램에서 텍스트가 예상과 다르게 보이는지 확인한 "
                        "뒤, 설정 창에서 '대치 켜기'를 다시 체크해 주세요.")
                    return

                if i != len(stages) - 1:
                    time.sleep(stage_gaps[i])

            if self.on_expand:
                try:
                    self.on_expand(abbr, expanded_text)
                except Exception:
                    pass
        except Exception:
            traceback.print_exc()
        finally:
            self._finish_expand()

    def _render(self, text):
        """동적 확장 플레이스홀더 처리.

        지원: {date}, {date:포맷}, {time}, {time:포맷}, {clipboard}, {cursor}, {nl}
        반환: (완성 텍스트, 커서를 왼쪽으로 몇 칸 옮길지)
        """
        now = datetime.datetime.now()
        out = []
        i = 0
        n = len(text)
        cursor_back = 0

        while i < n:
            if text[i] == "{":
                end = text.find("}", i)
                if end != -1:
                    token = text[i + 1:end]
                    key = token.split(":", 1)[0].strip().lower()
                    fmt = token.split(":", 1)[1] if ":" in token else None

                    if key == "date":
                        out.append(now.strftime(fmt) if fmt else now.strftime("%Y-%m-%d"))
                        i = end + 1
                        continue
                    if key == "time":
                        out.append(now.strftime(fmt) if fmt else now.strftime("%H:%M"))
                        i = end + 1
                        continue
                    if key == "clipboard":
                        try:
                            out.append(pyperclip.paste())
                        except Exception:
                            pass
                        i = end + 1
                        continue
                    if key == "nl":
                        out.append("\n")
                        i = end + 1
                        continue
                    if key == "cursor":
                        # 이 지점 이후 글자 수만큼 커서를 왼쪽으로 이동시켜야 함
                        rest = text[end + 1:]
                        # rest 안의 플레이스홀더도 대략 길이 계산 위해 단순 렌더
                        cursor_back = len(self._render_plain(rest, now))
                        i = end + 1
                        continue
                # 알 수 없는 토큰은 그대로
                out.append(text[i])
                i += 1
            else:
                out.append(text[i])
                i += 1

        return "".join(out), cursor_back

    def _render_plain(self, text, now):
        """{cursor} 뒤쪽 길이 계산용: cursor를 제외한 나머지 플레이스홀더만 렌더."""
        result, _ = self._render(text.replace("{cursor}", ""))
        return result
