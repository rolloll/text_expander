"""커맨드 팔레트(Ctrl+; 빠른 삽입)와 확장 완료 HUD 토스트.

둘 다 SettingsWindow(메인 설정 창)와는 별개인, 화면에 떠 있는 보조 Tk 창이다.
- CommandPalette: 어디서든 전역 단축키로 열어 약어를 검색해 바로 삽입한다. 실제
  타이핑 안 하고 골라서 넣는 것이므로 지울 게 없다 — engine.Engine.insert_text가
  이를 위해 만들어졌다.
- HudToast: 확장이 일어날 때마다(팔레트 삽입 포함) 잠깐 뜨는 알림. 사용자가 지금
  타이핑 중인 대상 창의 포커스를 절대 가져가면 안 되므로, Windows
  WS_EX_NOACTIVATE 확장 스타일을 직접 걸어 활성화되지 않는 창으로 만든다
  (Tkinter가 이 옵션을 직접 지원하지 않아 ctypes로 처리).
"""
import ctypes
import tkinter as tk

import theme

user32 = ctypes.windll.user32
kernel32 = ctypes.windll.kernel32

_GWL_EXSTYLE = -20
_WS_EX_NOACTIVATE = 0x08000000
_WS_EX_TOOLWINDOW = 0x00000080

user32.GetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int]
user32.GetWindowLongPtrW.restype = ctypes.c_size_t
user32.SetWindowLongPtrW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_size_t]
user32.SetWindowLongPtrW.restype = ctypes.c_size_t
user32.SetForegroundWindow.argtypes = [ctypes.c_void_p]
user32.GetForegroundWindow.restype = ctypes.c_void_p
user32.GetWindowThreadProcessId.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
user32.GetWindowThreadProcessId.restype = ctypes.c_ulong
user32.AttachThreadInput.argtypes = [ctypes.c_ulong, ctypes.c_ulong, ctypes.c_bool]
user32.BringWindowToTop.argtypes = [ctypes.c_void_p]
user32.SetFocus.argtypes = [ctypes.c_void_p]
kernel32.GetCurrentThreadId.restype = ctypes.c_ulong


def _make_noactivate(hwnd):
    """이 창이 절대 활성화(포커스)되지 않도록 확장 스타일을 건다. 반드시 창이
    실제로 화면에 나타나기 전에 걸어야 한다 — 이미 활성화된 뒤에 걸면 이번에
    빼앗긴 포커스는 되돌아오지 않는다."""
    style = user32.GetWindowLongPtrW(hwnd, _GWL_EXSTYLE)
    style |= _WS_EX_NOACTIVATE | _WS_EX_TOOLWINDOW
    user32.SetWindowLongPtrW(hwnd, _GWL_EXSTYLE, style)


def _force_foreground(hwnd):
    """이 프로세스가 지금 포그라운드가 아닌 상태(전역 단축키로 막 깨어난 참이라
    실제 마지막 입력은 다른 창의 스레드가 받은 상태)에서 새로 띄운 창을 실제로
    활성화시킨다.

    Windows는 보통 "마지막으로 입력을 받은 스레드가 아니면" SetForegroundWindow를
    조용히 무시한다(포커스 강탈 방지 정책) — 전역 후크로 열리는 팔레트가 바로 이
    상황이라, 그냥 SetForegroundWindow만 부르면 창은 보이는데 키 입력은 여전히
    원래 포그라운드 창(예: 메모장)으로 들어가는 문제가 실제로 확인됐다. 표준
    우회법은 현재 포그라운드 창의 스레드에 우리 스레드의 입력 큐를 잠깐
    연결(AttachThreadInput)해 "같은 입력 큐" 취급을 받게 만든 뒤 요청하는 것이다.
    """
    target_thread = kernel32.GetCurrentThreadId()
    fg_hwnd = user32.GetForegroundWindow()
    fg_thread = user32.GetWindowThreadProcessId(fg_hwnd, None) if fg_hwnd else 0
    attached = False
    if fg_thread and fg_thread != target_thread:
        attached = bool(user32.AttachThreadInput(target_thread, fg_thread, True))
    try:
        user32.SetForegroundWindow(hwnd)
        user32.BringWindowToTop(hwnd)
        user32.SetFocus(hwnd)
    finally:
        if attached:
            user32.AttachThreadInput(target_thread, fg_thread, False)


class HudToast:
    """확장 결과를 잠깐 보여주는 알림(예: ";sig → 감사합니다...")."""

    def __init__(self, root, duration_ms=3200):
        self.root = root
        self.duration_ms = duration_ms
        self.win = None
        self._hide_job = None
        self._built = False

    def show(self, abbr, text):
        """어느 스레드에서나 안전하게 호출 가능 — 실제 Tk 작업은 메인 스레드로 넘긴다."""
        preview = text.replace("\n", " ⏎ ").strip()
        if len(preview) > 70:
            preview = preview[:69] + "…"
        self.root.after(0, lambda: self._show(abbr, preview))

    def _show(self, abbr, preview):
        if not self._built:
            self._build()
        self.lbl_abbr.configure(text=abbr)
        self.lbl_text.configure(text=preview)
        self._position()
        self.win.deiconify()
        if self._hide_job:
            self.root.after_cancel(self._hide_job)
        self._hide_job = self.root.after(self.duration_ms, self.hide)

    def hide(self):
        if self._hide_job:
            self.root.after_cancel(self._hide_job)
            self._hide_job = None
        if self.win is not None:
            self.win.withdraw()

    def _build(self):
        self.win = tk.Toplevel(self.root)
        self.win.withdraw()  # noactivate 스타일을 걸기 전까지는 절대 보이면 안 됨
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.update_idletasks()
        _make_noactivate(self.win.winfo_id())

        frame = tk.Frame(self.win, bg=theme.FG, padx=14, pady=11)
        frame.pack()
        row = tk.Frame(frame, bg=theme.FG)
        row.pack(anchor="w")
        self.lbl_abbr = tk.Label(row, bg=theme.FG, fg="#ff6a4d",
                                   font=(theme.FONT_FAMILY_MONO, 11, "bold"))
        self.lbl_abbr.pack(side="left")
        tk.Label(row, text=" → ", bg=theme.FG, fg=theme.WHITE,
                  font=(theme.FONT_FAMILY, 10)).pack(side="left")
        self.lbl_text = tk.Label(row, bg=theme.FG, fg=theme.WHITE, font=(theme.FONT_FAMILY, 10))
        self.lbl_text.pack(side="left")
        tk.Label(frame, text="Ctrl+Z 로 되돌릴 수 있습니다", bg=theme.FG, fg="#b8b6b5",
                  font=(theme.FONT_FAMILY, 8)).pack(anchor="w", pady=(4, 0))

        # 클릭하면 바로 닫기(광고 토스트처럼 오래 남아있지 않게).
        for w in (self.win, frame, row, self.lbl_abbr, self.lbl_text):
            w.bind("<Button-1>", lambda _e: self.hide())
        self._built = True

    def _position(self):
        self.win.update_idletasks()
        w = self.win.winfo_reqwidth()
        h = self.win.winfo_reqheight()
        sw = self.win.winfo_screenwidth()
        sh = self.win.winfo_screenheight()
        x = sw - w - 20
        y = sh - h - 56  # 작업 표시줄 높이만큼 여유
        self.win.geometry(f"{w}x{h}+{x}+{y}")


class CommandPalette:
    """Ctrl+; 로 여는 전역 빠른 삽입 검색창. 활성 언어 그룹 전체에서 켜져 있는
    (enabled) 스니펫만 검색 대상으로 삼는다(꺼둔 스니펫은 팔레트에서도 안 보임)."""

    MAX_RESULTS = 8

    def __init__(self, root, store, engine):
        self.root = root
        self.store = store
        self.engine = engine
        self.win = None
        self.target_hwnd = None
        self.items = []       # 현재 검색 결과 (store 스니펫 dict 목록)
        self.sel_index = 0
        self.row_frames = []

    def toggle(self):
        if self.win is not None and self.win.winfo_exists():
            self.close()
        else:
            self.open()

    def open(self):
        # 팔레트 자신이 곧 포커스를 가져갈 것이므로, 지금(단축키를 누른 바로 그
        # 순간) 포커스였던 창을 기억해둬야 나중에 골랐을 때 그 창에 다시 넣을 수
        # 있다.
        self.target_hwnd = user32.GetForegroundWindow()
        if self.win is not None and self.win.winfo_exists():
            self.win.destroy()
        self._build()

    def close(self):
        if self.win is not None:
            self.win.destroy()
            self.win = None

    def _build(self):
        self.win = tk.Toplevel(self.root)
        self.win.overrideredirect(True)
        self.win.attributes("-topmost", True)
        self.win.configure(bg=theme.FG)  # 2px 테두리처럼 보이도록 바깥 프레임을 FG로

        card = tk.Frame(self.win, bg=theme.BG)
        card.pack(padx=2, pady=2)

        header = tk.Frame(card, bg=theme.BG, padx=12, pady=10)
        header.pack(fill="x")
        tk.Frame(card, bg=theme.FG, height=2).pack(fill="x")
        tk.Label(header, text="BREVIA", bg=theme.BG, fg=theme.ACCENT_DARK,
                  font=(theme.FONT_FAMILY, 9, "bold")).pack(side="left")
        self.var_query = tk.StringVar()
        entry = tk.Entry(header, textvariable=self.var_query, bg=theme.BG, fg=theme.FG,
                          relief="flat", bd=0, highlightthickness=0,
                          font=(theme.FONT_FAMILY_MONO, 13), insertbackground=theme.FG,
                          width=32)
        entry.pack(side="left", padx=10, fill="x", expand=True)
        tk.Label(header, text="Esc", bg=theme.BG, fg=theme.MUTED_45,
                  font=(theme.FONT_FAMILY_MONO, 9)).pack(side="right")

        self.list_frame = tk.Frame(card, bg=theme.BG)
        self.list_frame.pack(fill="both")

        footer = tk.Frame(card, bg=theme.BG, padx=12, pady=7)
        footer.pack(fill="x")
        tk.Frame(card, bg=theme.MUTED_20, height=1).pack(fill="x", before=footer)
        tk.Label(footer, text="↑↓ 이동 · Enter 삽입 · Esc 닫기 · 설명/내용도 검색합니다",
                  bg=theme.BG, fg=theme.MUTED_45, font=(theme.FONT_FAMILY_MONO, 8)).pack(anchor="w")

        entry.bind("<KeyRelease>", self._on_key_release)
        entry.bind("<Up>", lambda e: self._move(-1))
        entry.bind("<Down>", lambda e: self._move(1))
        entry.bind("<Return>", lambda e: self._pick_selected())
        entry.bind("<Escape>", lambda e: self._cancel())
        self.win.bind("<FocusOut>", self._on_focus_out)

        self._refresh_results()
        self._position()
        self.win.deiconify()
        self.win.lift()
        self.win.update_idletasks()
        # 전역 단축키로 열렸을 때는 지금 실제 입력 포커스가 우리 프로세스가 아닌
        # 방금 전 활성 창(예: 메모장)에 있으므로, 그냥 focus_force()만으로는
        # 창은 보여도 키 입력이 여전히 그쪽으로 들어간다 — 실제로 겪은 문제.
        _force_foreground(self.win.winfo_id())
        entry.focus_force()

    def _position(self):
        self.win.update_idletasks()
        w = 520
        sw = self.win.winfo_screenwidth()
        sh = self.win.winfo_screenheight()
        x = (sw - w) // 2
        y = int(sh * 0.22)
        self.win.geometry(f"{w}x{self.win.winfo_reqheight()}+{x}+{y}")

    def _on_focus_out(self, _evt=None):
        # 포커스가 팔레트 밖(다른 프로그램)으로 완전히 나갔을 때만 닫는다 — 창
        # 안의 다른 위젯으로 옮겨가는 경우엔 매번 FocusOut/FocusIn이 짧게 발생할
        # 수 있어 약간의 지연 뒤 실제로 팔레트가 여전히 비활성 상태인지 다시 확인.
        self.root.after(120, self._close_if_really_unfocused)

    def _close_if_really_unfocused(self):
        if self.win is None:
            return
        try:
            if self.win.focus_displayof() is None:
                self._cancel()
        except tk.TclError:
            pass

    def _all_enabled_snippets(self):
        result = []
        for lang in self.store.active_languages():
            for s in self.store.all(lang):
                if s.get("enabled", True):
                    result.append(s)
        return result

    def _on_key_release(self, event):
        if event.keysym in ("Up", "Down", "Return", "Escape"):
            return
        self._refresh_results()

    def _refresh_results(self):
        query = self.var_query.get().strip().lower()
        items = self._all_enabled_snippets()
        if query:
            items = [s for s in items if query in s["abbr"].lower()
                     or query in s.get("note", "").lower() or query in s.get("text", "").lower()]
        self.items = items[:self.MAX_RESULTS]
        self.sel_index = 0
        self._render_rows()

    def _render_rows(self):
        for w in self.list_frame.winfo_children():
            w.destroy()
        self.row_frames = []

        if not self.items:
            tk.Label(self.list_frame, text="일치하는 약어가 없습니다.", bg=theme.BG,
                      fg=theme.MUTED_60, font=(theme.FONT_FAMILY, 10),
                      padx=14, pady=14, anchor="w").pack(fill="x")
            return

        for i, s in enumerate(self.items):
            selected = i == self.sel_index
            row_bg = theme.ROW_SELECT_BG if selected else theme.BG
            row = tk.Frame(self.list_frame, bg=row_bg, cursor="hand2")
            row.pack(fill="x")
            bar = tk.Frame(row, bg=theme.ACCENT if selected else row_bg, width=4)
            bar.pack(side="left", fill="y")
            inner = tk.Frame(row, bg=row_bg, padx=10, pady=7)
            inner.pack(side="left", fill="x", expand=True)
            lbl_abbr = tk.Label(inner, text=s["abbr"], bg=row_bg, fg=theme.ACCENT_DARK,
                                  font=(theme.FONT_FAMILY_MONO, 11, "bold"))
            lbl_abbr.pack(side="left")
            preview = s.get("text", "").replace("\n", " ⏎ ")
            if len(preview) > 60:
                preview = preview[:59] + "…"
            lbl_text = tk.Label(inner, text=preview, bg=row_bg, fg=theme.FG,
                                  font=(theme.FONT_FAMILY, 9))
            lbl_text.pack(side="left", padx=(9, 0))
            widgets = [row, bar, inner, lbl_abbr, lbl_text]
            if selected:
                hint = tk.Label(inner, text="Enter", bg=row_bg, fg=theme.MUTED_50,
                                  font=(theme.FONT_FAMILY_MONO, 8))
                hint.pack(side="right")
                widgets.append(hint)
            for w in widgets:
                w.bind("<Button-1>", lambda _e, idx=i: self._pick(idx))
            self.row_frames.append(row)

    def _move(self, delta):
        if not self.items:
            return
        self.sel_index = (self.sel_index + delta) % len(self.items)
        self._render_rows()

    def _pick_selected(self):
        if self.items:
            self._pick(self.sel_index)

    def _pick(self, index):
        item = self.items[index]
        self.close()
        self._restore_target_and_insert(item["abbr"], item["text"])

    def _cancel(self):
        target = self.target_hwnd
        self.close()
        if target:
            user32.SetForegroundWindow(target)

    def _restore_target_and_insert(self, abbr, text):
        target = self.target_hwnd
        if target:
            user32.SetForegroundWindow(target)
        # SetForegroundWindow가 실제로 반영될 시간을 아주 짧게 준다 — 대상 창이
        # 포커스를 완전히 되찾기 전에 SendInput을 보내면 팔레트가 있던 자리(이미
        # 사라진 창)로 입력이 가거나 아예 씹힐 수 있다.
        self.root.after(60, lambda: self.engine.insert_text(abbr, text))
