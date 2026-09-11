"""설정/스니펫 편집 창 (Tkinter) — 언어별 관리 + 가져오기/내보내기.

비주얼 스타일은 Brevia 목업(디자인 캔버스)의 스타일을 그대로 옮긴 것이다 — 오프화이트
배경, 각진 1px 보더, 포인트 색(주황-빨강) 강조, 약어/경로는 모노스페이스. 색상/폰트
토큰은 theme.py에 모아뒀다. 커스텀 타이틀바·커맨드 팔레트·모달 오버레이 등은 아직
이식하지 않았다(1단계: 비주얼 + 스니펫별 켜기/끄기 토글만).
"""
import os
import re
import sys
import tkinter as tk
from tkinter import ttk, messagebox, filedialog, simpledialog
import tkinter.font as tkfont

import store as store_mod
from store import DuplicateAbbrError, CasefoldCollisionError
import autostart
import theme

try:
    from _version import __version__
except ImportError:
    __version__ = None  # 아직 빌드된 적 없는 소스 실행 상태

MAX_ABBR_LEN = 60
# 기호로 시작하지 않는 순수 영문/숫자 약어는 한글 IME 조합 중 오작동 가능성이 있음
_UNSAFE_ABBR_RE = re.compile(r"^[A-Za-z0-9]+$")

TOKENS = ["{date}", "{date:%Y년 %m월 %d일}", "{time}", "{clipboard}", "{cursor}", "{nl}"]

# 스니펫 표의 각 칼럼 픽셀 폭. Label의 width=N(문자 셀 수)은 한글/영문 폭이 달라
# 칼럼이 행마다 들쭉날쭉해지므로, 대신 고정 픽셀 폭 Frame으로 감싸고 그 안의 텍스트를
# 실제 렌더링 폭 기준으로 잘라(_ellipsize) 표처럼 항상 정렬되게 한다.
COL_ABBR_PX = 150
COL_NOTE_PX = 190
COL_TOGGLE_PX = 56

HELP_TEXT_KO = """Brevia 사용법 (한국어)

1. 약어 등록: [스니펫] 탭에서 '새 항목'을 누르고 약어와 확장 텍스트를 입력한 뒤
   '저장'을 누르세요.
2. 사용하기: 아무 프로그램에서나 등록한 약어를 입력하면 자동으로 지정한 텍스트로
   바뀝니다. 예) ;sig 입력 → 메일 서명으로 자동 치환.
3. 약어는 ;, / 같은 기호로 시작하는 것을 권장합니다. 한글 입력 중 오작동을 줄여줍니다.
4. 창을 닫아도 프로그램은 종료되지 않고 트레이(시계 옆 ∧ 화살표)에서 계속 동작합니다.
5. 다시 열려면 트레이의 주황 B 아이콘을 더블클릭하세요.
6. 완전히 끄려면 [설정] 탭의 '프로그램 종료' 버튼을 누르세요.
7. [설정] 탭에서 대치 켜기/끄기, 대소문자 구분, 트리거 방식, Windows 시작과 동시에
   실행할지 여부를 관리할 수 있습니다.
8. 각 스니펫 오른쪽의 스위치로 개별 약어만 켜고 끌 수 있습니다(삭제하지 않고 잠시
   비활성화).
9. 약어를 잊었으면 어디서든 Ctrl+; 를 눌러 빠른 삽입 창을 열고, 약어·설명·내용으로
   검색해 Enter나 클릭으로 바로 삽입하세요. Esc로 닫습니다.

동적 확장: 확장 텍스트에 {date}, {time}, {clipboard}, {cursor}, {nl} 을 넣으면 실제로
입력되는 순간의 값으로 자동 채워집니다."""

HELP_TEXT_EN = """Brevia — Quick Guide (English)

1. Add an abbreviation: on the [Snippets] tab, click "New", fill in the abbreviation
   and the text it should expand to, then click "Save".
2. Using it: type a registered abbreviation in any program and it's instantly
   replaced with the text you set. e.g. typing ";sig" auto-fills your email signature.
3. Abbreviations starting with a symbol (";", "/") are recommended — they avoid
   misfires while typing in other languages (e.g. Korean IME).
4. Closing the window does not quit the app — it keeps running in the system tray
   (next to the clock; click the "^" arrow if it's hidden).
5. Double-click the orange "B" tray icon to reopen this window.
6. To fully quit, use the "Quit" button on the [Settings] tab.
7. The [Settings] tab lets you toggle expansion on/off, case sensitivity, the
   trigger mode, and whether the app launches automatically when Windows starts.
8. Each snippet has its own switch on the right to turn just that one on or off
   without deleting it.
9. Forgot an abbreviation? Press Ctrl+; anywhere to open quick insert, search by
   abbreviation/note/text, and press Enter or click to insert. Esc closes it.

Dynamic placeholders: put {date}, {time}, {clipboard}, {cursor}, or {nl} inside your
expansion text and they'll be filled in automatically at the moment of expansion."""


def _resource(name):
    """번들 리소스 경로 (PyInstaller onefile 대응)."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


def _font(size, weight="normal"):
    return (theme.FONT_FAMILY, size, weight)


def _mono(size, weight="normal"):
    return (theme.FONT_FAMILY_MONO, size, weight)


def _ellipsize(text, font, max_px):
    """tk.Label은 CSS의 text-overflow:ellipsis 같은 자동 말줄임을 지원하지 않고,
    width=N(문자 셀 수)을 넘는 텍스트를 잘라주지도 않는다 — 그냥 라벨 자체가
    넓어지거나 다음 위젯과 겹친다. 그래서 표시 전에 직접 잘라야 한다.

    문자 개수가 아니라 실제 렌더링 픽셀 폭(font.measure)으로 판단한다 — 이 앱은
    한글이 기본인데 한글 한 글자는 영문 한 글자보다 훨씬 넓게 그려져서, 글자 수
    기준으로 자르면 한글 텍스트만 유독 컬럼을 넘치는 문제가 생긴다.

    font: tkinter.font.Font 인스턴스(문자열/튜플이 아니라 실제 Font 객체여야
    .measure()를 쓸 수 있다).
    """
    text = text if "\n" not in text else text.split("\n", 1)[0]
    if font.measure(text) <= max_px:
        return text
    ellipsis_w = font.measure("…")
    lo, hi = 0, len(text)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if font.measure(text[:mid]) + ellipsis_w <= max_px:
            lo = mid
        else:
            hi = mid - 1
    return text[:lo].rstrip() + "…"


def _flat_button(parent, text, command=None, kind="ghost", font=None):
    """목업의 ghost/primary 버튼 스타일. relief='solid'+bd=1 이 tk.Button에서
    포커스와 무관하게 항상 보이는 각진 1px 보더를 만드는 유일하게 확실한 방법이다
    (highlightthickness 기반 보더는 버튼이 포커스를 받았을 때만 그려져 쓸 수 없었다)."""
    font = font or _font(10, "bold")
    if kind == "primary":
        btn = tk.Button(parent, text=text, command=command, bg=theme.ACCENT, fg="white",
                         activebackground=theme.ACCENT_DARK, activeforeground="white",
                         disabledforeground=theme.MUTED_60,
                         relief="flat", bd=0, highlightthickness=0,
                         font=font, padx=12, pady=5, cursor="hand2")
    else:
        btn = tk.Button(parent, text=text, command=command, bg=theme.BG, fg=theme.FG,
                         activebackground=theme.MUTED_20, activeforeground=theme.FG,
                         relief="solid", bd=1, highlightthickness=0,
                         font=font, padx=11, pady=5, cursor="hand2")
    return btn


def _flat_entry(parent, **kw):
    defaults = dict(bg="white", fg=theme.FG, relief="solid", bd=1,
                     highlightthickness=1, highlightbackground=theme.MUTED_40,
                     highlightcolor=theme.ACCENT, font=_font(10), insertbackground=theme.FG)
    defaults.update(kw)
    return tk.Entry(parent, **defaults)


class ToggleSwitch(tk.Canvas):
    """iOS 느낌의 플랫 on/off 스위치. 각진 디자인 언어에 맞춰 모서리는 그대로 두되
    (둥근 pill 모양 대신 사각형), 켜짐=포인트색 배경+오른쪽 흰 손잡이, 꺼짐=회색
    테두리만+왼쪽 회색 손잡이로 그린다."""

    def __init__(self, parent, value=False, command=None, width=32, height=16, bg=None):
        bg = bg or parent["bg"]
        super().__init__(parent, width=width, height=height, bg=bg,
                          highlightthickness=0, cursor="hand2")
        self.value = bool(value)
        self.command = command
        # 주의: self._w 는 Tkinter 위젯 내부가 Tcl 창 경로명을 저장하는 데 쓰는 예약된
        # 속성이라 여기 써버리면 이후 모든 Tk 호출이 깨진다(실제로 겪은 버그) — 반드시
        # 다른 이름을 쓸 것.
        self._sw_width, self._sw_height = width, height
        self.bind("<Button-1>", self._on_click)
        self._draw()

    def _draw(self):
        self.delete("all")
        w, h, pad = self._sw_width, self._sw_height, 2
        knob = h - 2 * pad
        if self.value:
            self.create_rectangle(0, 0, w, h, fill=theme.ACCENT, outline="")
            self.create_rectangle(w - pad - knob, pad, w - pad, pad + knob, fill="white", outline="")
        else:
            self.create_rectangle(1, 1, w - 1, h - 1, fill=self["bg"], outline=theme.MUTED_45)
            self.create_rectangle(pad, pad, pad + knob, pad + knob, fill=theme.MUTED_40, outline="")

    def _on_click(self, _evt=None):
        self.set(not self.value, fire=True)

    def set(self, value, fire=False):
        self.value = bool(value)
        self._draw()
        if fire and self.command:
            self.command(self.value)


class Segmented(tk.Frame):
    """목업의 세그먼트 버튼(예: 즉시/구분자, KO/EN). 옵션은 (value, label) 튜플 목록."""

    def __init__(self, parent, options, value, command, bg=None):
        bg = bg or parent["bg"]
        super().__init__(parent, bg=theme.FG, highlightthickness=0)
        self.options = options
        self.command = command
        self.value = value
        self._labels = {}
        for i, (val, label) in enumerate(options):
            lbl = tk.Label(self, text=label, font=_font(9, "bold"), padx=10, pady=4, cursor="hand2")
            lbl.grid(row=0, column=i, padx=(1 if i else 0, 0), pady=1)
            lbl.bind("<Button-1>", lambda _e, v=val: self._pick(v))
            self._labels[val] = lbl
        self._refresh()

    def _pick(self, val):
        if val != self.value:
            self.value = val
            self._refresh()
            self.command(val)

    def _refresh(self):
        for val, lbl in self._labels.items():
            if val == self.value:
                lbl.configure(bg=theme.FG, fg="white")
            else:
                lbl.configure(bg=theme.BG, fg=theme.MUTED_65)

    def set(self, value):
        self.value = value
        self._refresh()


class SettingsWindow:
    """스니펫을 언어 그룹별로 편집하고 설정을 바꾸는 창.

    Tkinter 특성상 위젯은 메인스레드(root)에서만 다뤄야 하므로,
    다른 스레드에서 open()을 호출할 때는 root.after로 넘겨 사용한다.
    """

    def __init__(self, root, store, on_change=None, on_quit=None, on_open_palette=None):
        self.root = root
        self.store = store
        self.on_change = on_change
        self.on_quit = on_quit      # 완전 종료 콜백 (메인 스레드에서 호출됨)
        self.on_open_palette = on_open_palette  # "빠른 삽입" 행의 "열어 보기" 버튼용
        self.win = None
        self.cur_lang = None       # 현재 선택된 언어
        self.editing_abbr = None   # 편집 중 항목의 원래 약어
        self.dirty = False         # 편집 패널에 미저장 변경이 있는지
        self.query = ""            # 스니펫 검색어
        self.row_widgets = []      # 현재 그려진 행 위젯들 (검색/새로고침 시 정리용)
        self.selected_row_frame = None
        self.tab = "snippets"

    def open(self):
        if self.win is not None and tk.Toplevel.winfo_exists(self.win):
            self._sync_from_store()
            self.win.deiconify()
            self.win.lift()
            self.win.focus_force()
            return
        self._build()

    def refresh_if_open(self):
        """트레이 등 외부에서 설정이 바뀌었을 때, 창이 열려 있으면 값 동기화."""
        if self.win is not None and tk.Toplevel.winfo_exists(self.win):
            self._sync_from_store()

    # ---------------- UI 구성 ----------------
    def _build(self):
        self.win = tk.Toplevel(self.root)
        title = f"Brevia v{__version__}" if __version__ else "Brevia"
        self.win.title(title)
        self.win.geometry("1120x680")
        self.win.minsize(980, 520)
        self.win.configure(bg=theme.BG)
        self.win.protocol("WM_DELETE_WINDOW", self._on_close)
        try:
            self.win.iconbitmap(_resource("appicon.ico"))
        except Exception:
            pass

        self._build_tab_bar(self.win)

        body = tk.Frame(self.win, bg=theme.BG)
        body.pack(fill="both", expand=True)
        body.grid_rowconfigure(0, weight=1)
        body.grid_columnconfigure(0, weight=1)

        snippets_tab = tk.Frame(body, bg=theme.BG)
        settings_tab = tk.Frame(body, bg=theme.BG)
        help_tab = tk.Frame(body, bg=theme.BG)
        for f in (snippets_tab, settings_tab, help_tab):
            f.grid(row=0, column=0, sticky="nsew")
        self._tab_frames = {"snippets": snippets_tab, "settings": settings_tab, "help": help_tab}

        self._build_snippets_tab(snippets_tab)
        self._build_settings_tab(settings_tab)
        self._build_help_tab(help_tab)
        self._show_tab("snippets")

        # 하단 안내 (탭과 무관하게 항상 보임)
        status = tk.Frame(self.win, bg=theme.BG, padx=14, pady=6)
        status.pack(fill="x", side="bottom")
        tk.Label(status, bg=theme.BG, fg=theme.MUTED_55, font=_font(9),
                  text="창을 닫으면 트레이(시계 옆 ∧)로 최소화되어 계속 동작합니다. "
                       "완전히 끄려면 '설정' 탭의 '프로그램 종료'를 누르세요.").pack(side="left")

        # 초기 언어 선택.
        langs = self.store.languages()
        if langs:
            self.cur_lang = None  # _on_lang_change의 "이미 같으면 무시" 가드를 피하려고 None에서 시작
            self._set_lang(langs[0], skip_dirty_check=True)

        self.win.lift()
        self.win.focus_force()

    def _build_tab_bar(self, parent):
        bar = tk.Frame(parent, bg=theme.BG, height=38)
        bar.pack(fill="x", side="top")
        border = tk.Frame(parent, bg=theme.FG, height=2)
        border.pack(fill="x", side="top")

        left = tk.Frame(bar, bg=theme.BG)
        left.pack(side="left", padx=(14, 0), pady=8)
        badge = tk.Label(left, text="B", bg=theme.ACCENT, fg="white", font=_font(10, "bold"),
                          width=2, height=1)
        badge.pack(side="left")
        tk.Label(left, text="BREVIA", bg=theme.BG, fg=theme.FG, font=_font(10, "bold"),
                  padx=8).pack(side="left")

        tabs = tk.Frame(bar, bg=theme.BG)
        tabs.pack(side="left", padx=(16, 0), pady=8)
        self._tab_labels = {}
        for key, text in (("snippets", "스니펫"), ("settings", "설정"), ("help", "도움말")):
            lbl = tk.Label(tabs, text=text, bg=theme.BG, fg=theme.MUTED_60, font=_font(10),
                            padx=10, cursor="hand2")
            lbl.pack(side="left")
            lbl.bind("<Button-1>", lambda _e, k=key: self._show_tab(k))
            self._tab_labels[key] = lbl

    def _show_tab(self, key):
        if key != self.tab and self.tab == "snippets" and not self._confirm_discard_if_dirty():
            return
        self.tab = key
        for k, lbl in self._tab_labels.items():
            if k == key:
                lbl.configure(fg=theme.FG, font=_font(10, "bold"))
            else:
                lbl.configure(fg=theme.MUTED_60, font=_font(10))
        self._tab_frames[key].tkraise()

    def _build_snippets_tab(self, parent):
        parent.grid_rowconfigure(2, weight=1)
        parent.grid_columnconfigure(0, weight=1)

        # 행 텍스트를 실제 픽셀 폭 기준으로 잘라내는 데 쓸 실제 Font 객체(튜플이 아님 —
        # .measure()가 필요하다). 행마다 새로 만들지 않도록 한 번만 만들어 재사용한다.
        self.font_abbr = tkfont.Font(family=theme.FONT_FAMILY_MONO, size=10, weight="bold")
        self.font_note = tkfont.Font(family=theme.FONT_FAMILY, size=9)

        # ---- 상단 바: 검색 + 언어 그룹 + 가져오기/내보내기/새 항목 ----
        topbar = tk.Frame(parent, bg=theme.BG, padx=14, pady=10)
        topbar.grid(row=0, column=0, sticky="ew")

        search_box = tk.Frame(topbar, bg="white", relief="solid", bd=1,
                               highlightthickness=1, highlightbackground=theme.MUTED_40)
        search_box.pack(side="left")
        tk.Label(search_box, text="⌕", bg="white", fg=theme.MUTED_50, font=_font(11)).pack(
            side="left", padx=(8, 2), pady=4)
        self.var_query = tk.StringVar()
        search_entry = tk.Entry(search_box, textvariable=self.var_query, bg="white", fg=theme.FG,
                                 relief="flat", bd=0, highlightthickness=0, font=_font(10), width=26)
        search_entry.pack(side="left", ipady=3, padx=(0, 8))
        self.var_query.trace_add("write", lambda *_: self._refresh())

        self.lang_bar = tk.Frame(topbar, bg=theme.BG)
        self.lang_bar.pack(side="left", padx=(10, 0))

        right = tk.Frame(topbar, bg=theme.BG)
        right.pack(side="right")
        _flat_button(right, "새 항목", self._new, kind="primary").pack(side="right")
        _flat_button(right, "내보내기", self._export).pack(side="right", padx=(0, 6))
        _flat_button(right, "가져오기", self._import).pack(side="right", padx=(0, 6))

        # ---- 표 헤더 ----
        header = tk.Frame(parent, bg=theme.BG, padx=14)
        header.grid(row=1, column=0, sticky="ew")
        tk.Frame(header, bg=theme.FG, height=2).pack(side="bottom", fill="x")
        hdr_font = _font(8, "bold")

        def hdr_cell(text, width_px, side="left"):
            cell = tk.Frame(header, bg=theme.BG, width=width_px, height=24)
            cell.pack(side=side, pady=5)
            cell.pack_propagate(False)
            tk.Label(cell, text=text, bg=theme.BG, fg=theme.MUTED_60, font=hdr_font,
                      anchor="w").pack(fill="both", expand=True)
            return cell

        # "사용" 칸은 side="right"로 먼저 오른쪽 끝 자리를 확보해야 한다 — 그 뒤에
        # side="left"+expand=True로 패킹되는 "확장 텍스트" 라벨이 남은 공간을 전부
        # 가져가 버리면 나중에 패킹되는 쪽엔 자리가 안 남기 때문이다(행 목록의
        # toggle_holder와 같은 이유).
        hdr_cell("사용", COL_TOGGLE_PX, side="right")
        hdr_cell("약어", COL_ABBR_PX)
        hdr_cell("설명", COL_NOTE_PX)
        tk.Label(header, text="확장 텍스트", bg=theme.BG, fg=theme.MUTED_60, font=hdr_font,
                  anchor="w").pack(side="left", fill="x", expand=True, pady=5)

        # ---- 스크롤되는 행 목록 (Treeview 대신 — 행마다 실제 토글 스위치 위젯이 필요) ----
        list_area = tk.Frame(parent, bg=theme.BG)
        list_area.grid(row=2, column=0, sticky="nsew")
        self.list_canvas = tk.Canvas(list_area, bg=theme.BG, highlightthickness=0)
        vsb = ttk.Scrollbar(list_area, orient="vertical", command=self.list_canvas.yview)
        self.list_canvas.configure(yscrollcommand=vsb.set)
        vsb.pack(side="right", fill="y")
        self.list_canvas.pack(side="left", fill="both", expand=True)
        self.list_inner = tk.Frame(self.list_canvas, bg=theme.BG)
        self._list_window = self.list_canvas.create_window((0, 0), window=self.list_inner, anchor="nw")
        self.list_inner.bind(
            "<Configure>", lambda e: self.list_canvas.configure(scrollregion=self.list_canvas.bbox("all")))
        self.list_canvas.bind(
            "<Configure>", lambda e: self.list_canvas.itemconfigure(self._list_window, width=e.width))
        # bind_all은 이 창 밖(다른 탭/다른 창)의 마우스 휠까지 가로채므로 쓰지 않는다.
        # 대신 캔버스와 그 안의 각 행 위젯에 직접 바인딩한다(_bind_scroll 참고) —
        # Tk에서 자식 위젯 위의 휠 이벤트는 부모로 자동 전파되지 않기 때문이다.
        self._bind_scroll(self.list_canvas)
        self._bind_scroll(self.list_inner)

        # ---- 하단 편집 패널 ----
        editor = tk.Frame(parent, bg=theme.SECTION_BG, padx=14, pady=12)
        editor.grid(row=3, column=0, sticky="ew")
        editor.grid_columnconfigure(1, weight=1)

        left_col = tk.Frame(editor, bg=theme.SECTION_BG)
        left_col.grid(row=0, column=0, sticky="n", padx=(0, 16))
        tk.Label(left_col, text="약어", bg=theme.SECTION_BG, fg=theme.MUTED_50,
                  font=_font(8, "bold")).pack(anchor="w")
        self.ent_abbr = _flat_entry(left_col, font=_mono(11, "bold"), fg=theme.ACCENT_DARK, width=22)
        self.ent_abbr.pack(anchor="w", pady=(3, 6), ipady=3)
        tk.Label(left_col, text="설명 (선택)", bg=theme.SECTION_BG, fg=theme.MUTED_50,
                  font=_font(8, "bold")).pack(anchor="w")
        self.ent_note = _flat_entry(left_col, width=22)
        self.ent_note.pack(anchor="w", pady=(3, 6), ipady=3)
        btn_row = tk.Frame(left_col, bg=theme.SECTION_BG)
        btn_row.pack(anchor="w", fill="x", pady=(4, 0))
        self.btn_save = _flat_button(btn_row, "저장", self._save_snippet, kind="primary")
        self.btn_save.pack(side="left")
        _flat_button(btn_row, "되돌리기", self._revert_edit).pack(side="left", padx=6)
        tk.Label(btn_row, text="삭제", bg=theme.SECTION_BG, fg=theme.ACCENT_DARK, font=_font(10),
                  cursor="hand2").pack(side="right")
        for child in btn_row.winfo_children():
            if isinstance(child, tk.Label):
                child.bind("<Button-1>", lambda _e: self._delete())

        right_col = tk.Frame(editor, bg=theme.SECTION_BG)
        right_col.grid(row=0, column=1, sticky="nsew")
        right_col.grid_columnconfigure(0, weight=1)
        exp_head = tk.Frame(right_col, bg=theme.SECTION_BG)
        exp_head.pack(fill="x")
        tk.Label(exp_head, text="확장 텍스트", bg=theme.SECTION_BG, fg=theme.MUTED_50,
                  font=_font(8, "bold")).pack(side="left")
        chips = tk.Frame(exp_head, bg=theme.SECTION_BG)
        chips.pack(side="right")
        for tok in TOKENS:
            chip = tk.Label(chips, text=tok, bg=theme.SECTION_BG, fg=theme.MUTED_70,
                              font=_mono(8), relief="solid", bd=1, highlightthickness=0,
                              padx=5, pady=1, cursor="hand2")
            chip.pack(side="left", padx=2)
            chip.bind("<Button-1>", lambda _e, t=tok: self._insert_token(t))

        default_font = tkfont.nametofont("TkDefaultFont")
        self.txt = tk.Text(right_col, height=6, wrap="word", bg="white", fg=theme.FG,
                            relief="solid", bd=1, highlightthickness=0, padx=8, pady=6,
                            font=(default_font.actual("family"), default_font.actual("size")),
                            insertbackground=theme.FG)
        self.txt.pack(fill="both", expand=True, pady=(4, 0))
        for w in (self.ent_abbr, self.ent_note, self.txt):
            w.bind("<KeyRelease>", self._mark_dirty)

    def _bind_scroll(self, widget):
        """스니펫 목록 캔버스 위 어디서든(행/라벨/토글 포함) 마우스 휠로 스크롤되도록,
        bind_all 대신 위젯 각각에 직접 바인딩한다."""
        widget.bind("<MouseWheel>", self._on_mousewheel)

    def _on_mousewheel(self, event):
        self.list_canvas.yview_scroll(int(-event.delta / 120), "units")

    def _build_settings_tab(self, parent):
        wrap = tk.Frame(parent, bg=theme.BG, padx=24, pady=20)
        wrap.pack(fill="both", expand=True)

        def section(title):
            tk.Label(wrap, text=title, bg=theme.BG, fg=theme.ACCENT_DARK,
                      font=_font(8, "bold")).pack(anchor="w", pady=(18, 8))

        def row(label, sublabel=None):
            r = tk.Frame(wrap, bg=theme.BG)
            r.pack(fill="x")
            tk.Frame(r, bg=theme.MUTED_20, height=1).pack(fill="x", side="top")
            inner = tk.Frame(r, bg=theme.BG, pady=10)
            inner.pack(fill="x")
            textcol = tk.Frame(inner, bg=theme.BG)
            textcol.pack(side="left", fill="x", expand=True)
            tk.Label(textcol, text=label, bg=theme.BG, fg=theme.FG, font=_font(10, "bold"),
                      anchor="w").pack(anchor="w")
            if sublabel:
                tk.Label(textcol, text=sublabel, bg=theme.BG, fg=theme.MUTED_55, font=_font(9),
                          anchor="w", justify="left", wraplength=430).pack(anchor="w")
            ctrl = tk.Frame(inner, bg=theme.BG)
            ctrl.pack(side="right")
            return ctrl

        section("대치")

        c = row("대치 켜기", "끄면 모든 약어가 동작하지 않습니다")
        self.enabled_switch = ToggleSwitch(c, value=self.store.settings.get("enabled", True),
                                            command=lambda v: self._set_setting("enabled", v), bg=theme.BG)
        self.enabled_switch.pack()

        c = row("트리거 방식", "구분자 방식은 약어 뒤에 공백·마침표를 입력해야 확장됩니다")
        self.trigger_seg = Segmented(c, [("instant", "즉시"), ("delimiter", "구분자")],
                                      self.store.settings.get("trigger_mode", "instant"),
                                      lambda v: self._set_setting("trigger_mode", v), bg=theme.BG)
        self.trigger_seg.pack()

        c = row("대소문자 구분", ";SIG 와 ;sig 를 다른 약어로 취급")
        self.case_switch = ToggleSwitch(c, value=self.store.settings.get("match_case", True),
                                         command=self._toggle_match_case, bg=theme.BG)
        self.case_switch.pack()

        c = row("빠른 삽입 (Ctrl+;)", "약어를 잊었을 때 어떤 창에서든 검색해 넣습니다")
        if self.on_open_palette:
            _flat_button(c, "열어 보기", self.on_open_palette).pack()

        section("시스템")

        c = row("Windows 시작과 동시에 실행")
        self.startup_switch = ToggleSwitch(c, value=autostart.is_enabled(),
                                            command=self._toggle_autostart, bg=theme.BG)
        self.startup_switch.pack()

        c = row("데이터 위치")
        tk.Label(c, text=store_mod.BASE_DIR, bg=theme.BG, fg=theme.MUTED_55,
                  font=_mono(9)).pack(side="left", padx=(0, 10))
        _flat_button(c, "폴더 열기", self._open_data_folder).pack(side="left")

        tk.Frame(wrap, bg=theme.FG, height=2).pack(fill="x", pady=(22, 14))
        quit_row = tk.Frame(wrap, bg=theme.BG)
        quit_row.pack(fill="x")
        quit_btn = tk.Button(quit_row, text="프로그램 종료", command=self._quit_app,
                              bg=theme.BG, fg=theme.ACCENT_DARK, activebackground=theme.ACCENT,
                              activeforeground="white", relief="solid", bd=1, highlightthickness=0,
                              font=_font(10, "bold"), padx=12, pady=5, cursor="hand2")
        quit_btn.pack(side="left")
        tk.Label(quit_row, bg=theme.BG, fg=theme.MUTED_55, font=_font(9), justify="left",
                  wraplength=420,
                  text="종료하면 텍스트 대치가 더 이상 동작하지 않습니다. 창만 닫으면 "
                       "트레이에서 계속 동작합니다.").pack(side="left", padx=12)

    def _open_data_folder(self):
        try:
            os.startfile(store_mod.BASE_DIR)
        except OSError as e:
            messagebox.showerror("열기 실패", f"폴더를 열지 못했습니다:\n{e}", parent=self.win)

    def _build_help_tab(self, parent):
        frame = tk.Frame(parent, bg=theme.BG, padx=20, pady=16)
        frame.pack(fill="both", expand=True)

        default_font = tkfont.nametofont("TkDefaultFont")
        txt = tk.Text(frame, wrap="word", relief="flat", bd=0, padx=6, pady=6,
                      bg=theme.BG, fg=theme.FG, highlightthickness=0,
                      font=(default_font.actual("family"), default_font.actual("size")))
        sb = ttk.Scrollbar(frame, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        txt.pack(side="left", fill="both", expand=True)

        txt.insert("end", HELP_TEXT_KO + "\n\n" + ("─" * 44) + "\n\n" + HELP_TEXT_EN)
        txt.configure(state="disabled")  # 읽기 전용 안내문

    def _insert_token(self, token):
        self.txt.insert(tk.INSERT, token)
        self.txt.focus_set()
        self._mark_dirty()

    def _toggle_autostart(self, value):
        try:
            autostart.set_enabled(value)
        except OSError as e:
            self.startup_switch.set(autostart.is_enabled())  # 실패 시 실제 상태로 되돌림
            messagebox.showerror("설정 실패", f"시작 프로그램 등록에 실패했습니다:\n{e}", parent=self.win)

    def _sync_from_store(self):
        """트레이 등 외부 변경 이후 창을 다시 보일 때 위젯 값을 store/시스템 상태와 맞춘다."""
        self.enabled_switch.set(self.store.settings.get("enabled", True))
        self.case_switch.set(self.store.settings.get("match_case", True))
        self.trigger_seg.set(self.store.settings.get("trigger_mode", "instant"))
        self.startup_switch.set(autostart.is_enabled())
        self._refresh_lang_bar()

    def _set_setting(self, key, value):
        """스위치/세그먼트는 자신의 설정 키만 저장한다(다른 값을 덮어쓰지 않음)."""
        try:
            self.store.set_setting(key, value)
        except OSError as e:
            self._sync_from_store()  # 실제 저장된 값으로 위젯을 되돌림(반영 안 된 값이 보이지 않게)
            messagebox.showerror("저장 실패", f"설정을 저장하지 못했습니다:\n{e}", parent=self.win)
            return
        if self.on_change:
            self.on_change()

    def _toggle_match_case(self, value):
        """대소문자 구분을 끄기 전에, 대소문자만 다른 약어가 이미 있는지 확인한다.
        끈 상태에서는 엔진이 casefold 기준으로 매칭하므로, 그런 약어가 있으면 하나만
        실제로 동작하게 되어 혼란스럽다 — 충돌이 있으면 끄지 못하게 막는다."""
        if not value:  # 사용자가 "끄기"로 바꾸려는 시도
            conflicts = self.store.all_casefold_conflicts()
            if conflicts:
                pairs = "\n".join(f"  '{a}' ↔ '{b}'" for a, b in conflicts[:10])
                more = f"\n... 외 {len(conflicts) - 10}건" if len(conflicts) > 10 else ""
                messagebox.showwarning(
                    "대소문자 구분을 끌 수 없음",
                    "대소문자만 다른 약어가 이미 등록되어 있어 끌 수 없습니다.\n"
                    "하나를 다른 약어로 바꾸거나 삭제한 뒤 다시 시도하세요.\n\n"
                    f"{pairs}{more}",
                    parent=self.win)
                self.case_switch.set(True)  # 스위치를 원래대로(켜짐) 되돌림
                return
        self._set_setting("match_case", value)

    # ---------------- 미저장 변경 처리 ----------------
    def _mark_dirty(self, _evt=None):
        self.dirty = True

    def _confirm_discard_if_dirty(self):
        """편집 중인 미저장 변경 처리. True=진행 가능, False=현재 화면에 머무름."""
        if not self.dirty:
            return True
        resp = messagebox.askyesnocancel(
            "저장하지 않은 변경사항",
            "편집 중인 내용이 저장되지 않았습니다.\n"
            "예=저장 후 계속 / 아니오=버리고 계속 / 취소=여기 머무르기",
            parent=self.win)
        if resp is None:
            return False
        if resp:
            return self._save_snippet()
        self.dirty = False
        return True

    # ---------------- 언어 그룹 바 ----------------
    def _refresh_lang_bar(self):
        for w in self.lang_bar.winfo_children():
            w.destroy()
        langs = self.store.languages()
        active = set(self.store.active_languages())
        group_box = tk.Frame(self.lang_bar, bg=theme.FG)
        group_box.pack(side="left")
        for i, lang in enumerate(langs):
            count = len(self.store.all(lang))
            is_cur = lang == self.cur_lang
            lbl = tk.Label(group_box, text=f"{lang} · {count}",
                            bg=theme.FG if is_cur else theme.BG,
                            fg="white" if is_cur else (theme.MUTED_60 if lang in active else theme.MUTED_40),
                            font=_font(9, "bold"), padx=9, pady=4, cursor="hand2")
            lbl.grid(row=0, column=i, padx=(1 if i else 0, 0), pady=1)
            lbl.bind("<Button-1>", lambda _e, l=lang: self._set_lang(l))
        manage = tk.Label(self.lang_bar, text="관리", bg=theme.BG, fg=theme.FG, font=_font(9, "bold"),
                            relief="solid", bd=1, padx=9, pady=4, cursor="hand2")
        manage.pack(side="left", padx=(6, 0))
        manage.bind("<Button-1>", self._open_lang_menu)

    def _open_lang_menu(self, event):
        menu = tk.Menu(self.win, tearoff=0)
        is_active = self.cur_lang in self.store.active_languages() if self.cur_lang else True
        menu.add_command(
            label=("✓ " if is_active else "") + "이 언어 사용",
            command=lambda: self._toggle_active(not is_active))
        menu.add_separator()
        menu.add_command(label="언어 추가...", command=self._add_language)
        menu.add_command(label="언어 삭제...", command=self._remove_language)
        menu.tk_popup(event.x_root, event.y_root)

    def _set_lang(self, lang, skip_dirty_check=False):
        if lang == self.cur_lang:
            return
        if not skip_dirty_check and not self._confirm_discard_if_dirty():
            return
        self.cur_lang = lang
        self._new(skip_dirty_check=True)
        self._refresh_lang_bar()
        self._refresh()

    def _toggle_active(self, value):
        if not self.cur_lang:
            return
        try:
            self.store.set_language_active(self.cur_lang, value)
        except OSError as e:
            messagebox.showerror("저장 실패", f"설정을 저장하지 못했습니다:\n{e}", parent=self.win)
            return
        self._refresh_lang_bar()
        if self.on_change:
            self.on_change()

    def _add_language(self):
        lang = simpledialog.askstring("언어 추가", "언어 코드를 입력하세요 (영문/숫자, 예: ja, zh, es):",
                                      parent=self.win)
        if not lang:
            return
        try:
            self.store.add_language(lang.strip())
        except ValueError as e:
            messagebox.showwarning("잘못된 코드", str(e), parent=self.win)
            return
        except OSError as e:
            messagebox.showerror("저장 실패", f"언어를 추가하지 못했습니다:\n{e}", parent=self.win)
            return
        self._set_lang(lang.strip())
        if self.on_change:
            self.on_change()

    def _remove_language(self):
        if not self.cur_lang:
            return
        if len(self.store.languages()) <= 1:
            messagebox.showwarning("삭제 불가", "언어 그룹은 최소 1개 이상 있어야 합니다.", parent=self.win)
            return
        if messagebox.askyesno("언어 삭제",
                               f"'{self.cur_lang}' 언어 그룹과 그 안의 모든 약어를 삭제할까요?\n"
                               f"(파일은 타임스탬프가 붙은 .removed-* 로 백업됩니다)", parent=self.win):
            try:
                self.store.remove_language(self.cur_lang)
            except OSError as e:
                messagebox.showerror("저장 실패", f"언어를 삭제하지 못했습니다:\n{e}", parent=self.win)
                return
            langs = self.store.languages()
            self.cur_lang = None  # 삭제된 언어이므로 dirty 체크 없이 강제 전환
            if langs:
                self._set_lang(langs[0], skip_dirty_check=True)
            else:
                self._refresh_lang_bar()
                self._refresh()
            if self.on_change:
                self.on_change()

    # ---------------- 가져오기 / 내보내기 ----------------
    def _export(self):
        if not self.cur_lang:
            return
        path = filedialog.asksaveasfilename(
            parent=self.win, title=f"'{self.cur_lang}' 내보내기",
            defaultextension=".csv",
            initialfile=f"snippets_{self.cur_lang}",
            filetypes=[("CSV", "*.csv"), ("JSON", "*.json")])
        if not path:
            return
        try:
            self.store.export(self.cur_lang, path)
            messagebox.showinfo("완료", f"내보냈습니다:\n{path}", parent=self.win)
        except OSError as e:
            messagebox.showerror("오류", f"내보내기 실패:\n{e}", parent=self.win)

    def _import(self):
        if not self.cur_lang:
            return
        path = filedialog.askopenfilename(
            parent=self.win, title=f"'{self.cur_lang}' 로 가져오기",
            filetypes=[("CSV", "*.csv"), ("JSON", "*.json"), ("JSON/CSV", "*.json *.csv")])
        if not path:
            return
        overwrite = messagebox.askyesno(
            "가져오기 방식",
            "같은 약어가 있으면 새 내용으로 덮어쓸까요?\n"
            "예 = 덮어쓰기 / 아니오 = 기존 유지", parent=self.win)
        try:
            added, skipped, invalid, casefold_conflicts = self.store.import_file(
                self.cur_lang, path, overwrite=overwrite)
            self._refresh_lang_bar()
            self._refresh()
            if self.on_change:
                self.on_change()
            msg = f"가져오기 완료\n추가/갱신: {added}건, 건너뜀(중복): {skipped}건"
            if invalid:
                msg += f"\n형식이 잘못되어 무시된 레코드: {invalid}건"
            if casefold_conflicts:
                msg += (f"\n대소문자만 다른 기존 약어와 충돌해 건너뜀: {casefold_conflicts}건"
                        f"\n(대소문자 구분이 꺼져 있어 안전을 위해 건너뛰었습니다)")
            messagebox.showinfo("완료", msg, parent=self.win)
        except (OSError, ValueError) as e:
            messagebox.showerror("오류", f"가져오기 실패:\n{e}", parent=self.win)

    # ---------------- 목록/편집 ----------------
    def _visible_snippets(self):
        if not self.cur_lang:
            return []
        items = self.store.all(self.cur_lang)
        q = self.var_query.get().strip().lower() if hasattr(self, "var_query") else ""
        if not q:
            return items
        return [s for s in items
                if q in s.get("abbr", "").lower() or q in s.get("note", "").lower()
                or q in s.get("text", "").lower()]

    def _refresh(self):
        for w in self.list_inner.winfo_children():
            w.destroy()
        self.row_widgets = []
        self.selected_row_frame = None

        rows = self._visible_snippets()
        if not rows:
            empty = tk.Frame(self.list_inner, bg=theme.BG, padx=16, pady=44)
            empty.pack(fill="x")
            q = self.var_query.get().strip() if hasattr(self, "var_query") else ""
            if q:
                kicker, title_txt, body_txt = "검색 결과 없음", "일치하는 약어가 없습니다", \
                    "검색어를 지우거나, 이 내용으로 새 약어를 만드세요."
            else:
                kicker, title_txt, body_txt = "빈 그룹", "이 그룹에는 약어가 없습니다", \
                    "첫 약어를 만들거나, 다른 컴퓨터에서 내보낸 CSV·JSON을 가져오세요."
            tk.Label(empty, text=kicker, bg=theme.BG, fg=theme.MUTED_45,
                      font=_font(8, "bold")).pack(anchor="w")
            tk.Label(empty, text=title_txt, bg=theme.BG, fg=theme.FG,
                      font=_font(15, "bold")).pack(anchor="w", pady=(6, 8))
            tk.Frame(empty, bg=theme.FG, height=2, width=220).pack(anchor="w")
            tk.Label(empty, text=body_txt, bg=theme.BG, fg=theme.MUTED_70, font=_font(9),
                      justify="left", wraplength=440).pack(anchor="w", pady=(8, 0))
            return

        for s in rows:
            self._build_row(s)

    def _build_row(self, snippet):
        abbr = snippet["abbr"]
        enabled = snippet.get("enabled", True)
        is_sel = abbr == self.editing_abbr
        row_bg = theme.ROW_SELECT_BG if is_sel else theme.BG

        row = tk.Frame(self.list_inner, bg=row_bg, cursor="hand2")
        row.pack(fill="x")
        tk.Frame(self.list_inner, bg=theme.MUTED_20, height=1).pack(fill="x")

        fg_abbr = theme.ACCENT_DARK if enabled else theme.MUTED_45
        fg_text = theme.FG if enabled else theme.MUTED_45
        fg_note = theme.MUTED_70 if enabled else theme.MUTED_45

        # 칼럼마다 고정 픽셀 폭 Frame(pack_propagate(False))으로 감싸서 행마다
        # 내용 길이가 달라도 표처럼 항상 정렬되게 한다 — Label의 width=N(문자 셀
        # 수)만으로는 한글/영문 폭 차이 때문에 칼럼이 들쭉날쭉해진다.
        abbr_cell = tk.Frame(row, bg=row_bg, width=COL_ABBR_PX, height=32)
        abbr_cell.pack(side="left", padx=(14, 0))
        abbr_cell.pack_propagate(False)
        lbl_abbr = tk.Label(abbr_cell, text=_ellipsize(abbr, self.font_abbr, COL_ABBR_PX - 6),
                              bg=row_bg, fg=fg_abbr, font=self.font_abbr, anchor="w")
        lbl_abbr.pack(fill="both", expand=True)

        note_cell = tk.Frame(row, bg=row_bg, width=COL_NOTE_PX, height=32)
        note_cell.pack(side="left")
        note_cell.pack_propagate(False)
        lbl_note = tk.Label(note_cell, text=_ellipsize(snippet.get("note", ""), self.font_note, COL_NOTE_PX - 10),
                              bg=row_bg, fg=fg_note, font=self.font_note, anchor="w")
        lbl_note.pack(fill="both", expand=True)

        preview = snippet.get("text", "").replace("\n", " ⏎ ")
        text_cell = tk.Frame(row, bg=row_bg)
        text_cell.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self._bind_scroll(text_cell)
        # width=1: Label의 기본 자연 폭은 text 내용 길이를 따라가므로, preview가 길면
        # (예: ';event') 아직 잘라내기 전인 이 시점에 label이 아주 넓은 폭을 요구해
        # text_cell(및 그 부모 row)의 요구 폭이 함께 부풀고, 그 여파로 뒤에 배치되는
        # toggle_holder가 보이는 영역 밖으로 밀려나 잘리는 문제가 있었다. width=1로
        # 자연 폭 요구를 최소화해두면 실제 표시 폭은 fill/expand로 그대로 채워지되,
        # 레이아웃 계산에는 텍스트 길이가 영향을 주지 않는다.
        lbl_text = tk.Label(text_cell, text=preview, bg=row_bg, fg=fg_text, font=self.font_note,
                              anchor="w", width=1)
        lbl_text.pack(fill="both", expand=True)
        # 확장 텍스트 칸은 창 폭에 따라 남는 공간이 계속 바뀌므로, 실제로 그려진 뒤의
        # 칸 폭을 기준으로 한 번 더 잘라낸다(Configure 시점엔 아직 폭이 0이라 미리
        # 계산할 수 없다).
        text_cell.bind("<Configure>", lambda e, lb=lbl_text, p=preview: lb.configure(
            text=_ellipsize(p, self.font_note, max(0, e.width - 4))))

        toggle_holder = tk.Frame(row, bg=row_bg, width=COL_TOGGLE_PX, height=32)
        # side="right"로 오른쪽 끝에서부터 확보해야 한다 — text_cell이 side="left"+
        # expand=True로 남은 공간을 전부 먼저 가져가 버리면(패킹 순서상 이 위젯보다
        # 먼저 배치됨) toggle_holder가 들어갈 자리가 아예 안 남는 문제가 있었다.
        toggle_holder.pack(side="right")
        toggle_holder.pack_propagate(False)
        toggle = ToggleSwitch(toggle_holder, value=enabled,
                               command=lambda v, a=abbr: self._on_toggle_enabled(a, v), bg=row_bg)
        toggle.place(relx=0.5, rely=0.5, anchor="center")

        for widget in (row, abbr_cell, lbl_abbr, note_cell, lbl_note, text_cell, lbl_text):
            widget.bind("<Button-1>", lambda _e, a=abbr: self._select_snippet(a))
            self._bind_scroll(widget)
        self._bind_scroll(toggle_holder)
        self.row_widgets.append(row)

    def _on_toggle_enabled(self, abbr, value):
        try:
            self.store.set_enabled(self.cur_lang, abbr, value)
        except OSError as e:
            messagebox.showerror("저장 실패", f"설정을 저장하지 못했습니다:\n{e}", parent=self.win)
        self._refresh()
        if self.on_change:
            self.on_change()

    def _select_snippet(self, abbr):
        if abbr == self.editing_abbr:
            return
        if not self._confirm_discard_if_dirty():
            return
        item = next((s for s in self.store.all(self.cur_lang) if s["abbr"] == abbr), None)
        if not item:
            return
        self.editing_abbr = abbr
        self.ent_abbr.delete(0, "end"); self.ent_abbr.insert(0, item["abbr"])
        self.ent_note.delete(0, "end"); self.ent_note.insert(0, item.get("note", ""))
        self.txt.delete("1.0", "end"); self.txt.insert("1.0", item["text"])
        self.dirty = False
        self._refresh()

    def _revert_edit(self):
        if self.editing_abbr:
            self._select_snippet_force(self.editing_abbr)
        else:
            self._new(skip_dirty_check=True)

    def _select_snippet_force(self, abbr):
        """되돌리기 전용: dirty 확인 없이 강제로 다시 로드."""
        item = next((s for s in self.store.all(self.cur_lang) if s["abbr"] == abbr), None)
        if not item:
            return
        self.ent_abbr.delete(0, "end"); self.ent_abbr.insert(0, item["abbr"])
        self.ent_note.delete(0, "end"); self.ent_note.insert(0, item.get("note", ""))
        self.txt.delete("1.0", "end"); self.txt.insert("1.0", item["text"])
        self.dirty = False

    def _new(self, skip_dirty_check=False):
        if not skip_dirty_check and not self._confirm_discard_if_dirty():
            return
        self.editing_abbr = None
        self.ent_abbr.delete(0, "end")
        self.ent_note.delete(0, "end")
        self.txt.delete("1.0", "end")
        self.dirty = False
        self._refresh()

    def _save_snippet(self):
        if not self.cur_lang:
            return False
        abbr = self.ent_abbr.get().strip()
        text = self.txt.get("1.0", "end-1c")
        note = self.ent_note.get().strip()
        if not abbr:
            messagebox.showwarning("입력 필요", "약어를 입력하세요.", parent=self.win)
            return False
        if len(abbr) > MAX_ABBR_LEN:
            messagebox.showwarning("약어가 너무 깁니다",
                                   f"약어는 최대 {MAX_ABBR_LEN}자까지 가능합니다. (현재 {len(abbr)}자)",
                                   parent=self.win)
            return False
        if not text:
            messagebox.showwarning("입력 필요", "확장 텍스트를 입력하세요.", parent=self.win)
            return False
        if _UNSAFE_ABBR_RE.match(abbr):
            if not messagebox.askyesno(
                    "한글 입력기 주의",
                    f"'{abbr}'는 기호 없이 영문/숫자로만 된 약어입니다.\n"
                    "한글(IME) 입력 중에는 조합되기 전의 물리 키만 감지되어, 의도와 다른 "
                    "글자 수가 지워질 수 있습니다.\n\n"
                    "그래도 저장할까요? (예: ';'나 '/'로 시작하는 약어를 권장합니다)",
                    parent=self.win):
                return False
        try:
            self.store.upsert(self.cur_lang, abbr, text, note, original_abbr=self.editing_abbr)
        except DuplicateAbbrError:
            messagebox.showerror(
                "중복된 약어",
                f"'{abbr}' 약어는 이미 '{self.cur_lang}' 그룹에 있습니다.\n다른 약어를 사용하세요.",
                parent=self.win)
            return False
        except CasefoldCollisionError as e:
            existing, _ = str(e).split("|", 1)
            messagebox.showerror(
                "대소문자만 다른 약어 충돌",
                f"'{existing}' 약어와 대소문자만 다릅니다.\n"
                "현재 '대소문자 구분'이 꺼져 있어 하나만 실제로 동작하게 되므로 저장할 수 "
                "없습니다. 다른 약어를 쓰거나 '대소문자 구분'을 켜세요.",
                parent=self.win)
            return False
        except OSError as e:
            messagebox.showerror("저장 실패", f"저장하지 못했습니다:\n{e}", parent=self.win)
            return False
        self.editing_abbr = abbr
        self.dirty = False
        self._refresh_lang_bar()
        self._refresh()
        if self.on_change:
            self.on_change()
        return True

    def _delete(self):
        target = self.editing_abbr
        if not target:
            return
        if messagebox.askyesno("삭제 확인", f"'{target}' 항목을 삭제할까요?", parent=self.win):
            try:
                self.store.delete(self.cur_lang, target)
            except OSError as e:
                messagebox.showerror("삭제 실패", f"삭제하지 못했습니다:\n{e}", parent=self.win)
                return
            self.dirty = False
            self._new(skip_dirty_check=True)
            self._refresh_lang_bar()
            self._refresh()
            if self.on_change:
                self.on_change()

    def _on_close(self):
        # 창을 닫으면 종료가 아니라 트레이로 최소화 (텍스트 대치는 계속 동작, 편집 내용도 유지됨)
        self.win.withdraw()

    def _quit_app(self):
        if messagebox.askyesno("프로그램 종료",
                               "Brevia를 완전히 종료할까요?\n"
                               "종료하면 텍스트 대치가 더 이상 동작하지 않습니다.",
                               parent=self.win):
            if self.on_quit:
                self.on_quit()
