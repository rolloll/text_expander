"""설정/스니펫 편집 창 (Tkinter) — 언어별 관리 + 가져오기/내보내기."""
import os
import re
import sys
import tkinter as tk
from tkinter import ttk, messagebox, filedialog, simpledialog
import tkinter.font as tkfont

from store import DuplicateAbbrError, CasefoldCollisionError
import autostart

try:
    from _version import __version__
except ImportError:
    __version__ = None  # 아직 빌드된 적 없는 소스 실행 상태

MAX_ABBR_LEN = 60
# 기호로 시작하지 않는 순수 영문/숫자 약어는 한글 IME 조합 중 오작동 가능성이 있음
_UNSAFE_ABBR_RE = re.compile(r"^[A-Za-z0-9]+$")

HELP_TEXT_KO = """Text Expander 사용법 (한국어)

1. 약어 등록: [스니펫] 탭에서 '새 항목'을 누르고 약어와 확장 텍스트를 입력한 뒤
   '저장'을 누르세요.
2. 사용하기: 아무 프로그램에서나 등록한 약어를 입력하면 자동으로 지정한 텍스트로
   바뀝니다. 예) ;sig 입력 → 메일 서명으로 자동 치환.
3. 약어는 ;, / 같은 기호로 시작하는 것을 권장합니다. 한글 입력 중 오작동을 줄여줍니다.
4. 창을 닫아도 프로그램은 종료되지 않고 트레이(시계 옆 ∧ 화살표)에서 계속 동작합니다.
5. 다시 열려면 트레이의 파란 T 아이콘을 더블클릭하세요.
6. 완전히 끄려면 [설정] 탭의 '프로그램 종료' 버튼을 누르세요.
7. [설정] 탭에서 대치 켜기/끄기, 대소문자 구분, 트리거 방식, Windows 시작과 동시에
   실행할지 여부를 관리할 수 있습니다.

동적 확장: 확장 텍스트에 {date}, {time}, {clipboard}, {cursor}, {nl} 을 넣으면 실제로
입력되는 순간의 값으로 자동 채워집니다."""

HELP_TEXT_EN = """Text Expander — Quick Guide (English)

1. Add an abbreviation: on the [Snippets] tab, click "New", fill in the abbreviation
   and the text it should expand to, then click "Save".
2. Using it: type a registered abbreviation in any program and it's instantly
   replaced with the text you set. e.g. typing ";sig" auto-fills your email signature.
3. Abbreviations starting with a symbol (";", "/") are recommended — they avoid
   misfires while typing in other languages (e.g. Korean IME).
4. Closing the window does not quit the app — it keeps running in the system tray
   (next to the clock; click the "^" arrow if it's hidden).
5. Double-click the blue "T" tray icon to reopen this window.
6. To fully quit, use the "Quit" button on the [Settings] tab.
7. The [Settings] tab lets you toggle expansion on/off, case sensitivity, the
   trigger mode, and whether the app launches automatically when Windows starts.

Dynamic placeholders: put {date}, {time}, {clipboard}, {cursor}, or {nl} inside your
expansion text and they'll be filled in automatically at the moment of expansion."""


def _resource(name):
    """번들 리소스 경로 (PyInstaller onefile 대응)."""
    base = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, name)


class SettingsWindow:
    """스니펫을 언어 그룹별로 편집하고 설정을 바꾸는 창.

    Tkinter 특성상 위젯은 메인스레드(root)에서만 다뤄야 하므로,
    다른 스레드에서 open()을 호출할 때는 root.after로 넘겨 사용한다.
    """

    def __init__(self, root, store, on_change=None, on_quit=None):
        self.root = root
        self.store = store
        self.on_change = on_change
        self.on_quit = on_quit      # 완전 종료 콜백 (메인 스레드에서 호출됨)
        self.win = None
        self.cur_lang = None       # 현재 선택된 언어
        self.editing_abbr = None   # 편집 중 항목의 원래 약어
        self.dirty = False         # 편집 패널에 미저장 변경이 있는지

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
        title = f"Text Expander v{__version__}" if __version__ else "Text Expander"
        self.win.title(title)
        self.win.geometry("780x620")
        self.win.protocol("WM_DELETE_WINDOW", self._on_close)
        try:
            self.win.iconbitmap(_resource("appicon.ico"))
        except Exception:
            pass

        notebook = ttk.Notebook(self.win)
        notebook.pack(fill="both", expand=True)

        snippets_tab = ttk.Frame(notebook)
        settings_tab = ttk.Frame(notebook)
        help_tab = ttk.Frame(notebook)
        notebook.add(snippets_tab, text="스니펫")
        notebook.add(settings_tab, text="설정")
        notebook.add(help_tab, text="도움말")

        self._build_snippets_tab(snippets_tab)
        self._build_settings_tab(settings_tab)
        self._build_help_tab(help_tab)

        # 하단 안내 (탭과 무관하게 항상 보임)
        status = ttk.Frame(self.win, padding=(10, 4))
        status.pack(fill="x", side="bottom")
        ttk.Label(status, foreground="#888",
                  text="창을 닫으면 트레이(시계 옆 ∧)로 최소화되어 계속 동작합니다. "
                       "완전히 끄려면 '설정' 탭의 '프로그램 종료'를 누르세요.").pack(side="left")

        # 초기 언어 선택. self.cur_lang은 아직 None이므로(__init__) _on_lang_change가
        # 이 변수 대신 self.cur_lang을 직접 먼저 채워버리면, 그 안의 "선택값이 이미
        # 같으면 아무 것도 안 함" 가드가 걸려 목록 첫 갱신(_refresh)이 스킵되고 창을
        # 열어도 스니펫 목록이 빈 채로 나온다. var_lang만 채우고 실제 반영은
        # _on_lang_change에 맡긴다.
        langs = self.store.languages()
        self.cmb_lang["values"] = langs
        if langs:
            self.var_lang.set(langs[0])
        self._on_lang_change(skip_dirty_check=True)

        self.win.lift()
        self.win.focus_force()

    def _build_snippets_tab(self, parent):
        # ---- 언어 바 ----
        langbar = ttk.Frame(parent, padding=(10, 8))
        langbar.pack(fill="x")
        ttk.Label(langbar, text="언어 그룹:").pack(side="left")
        self.var_lang = tk.StringVar()
        self.cmb_lang = ttk.Combobox(langbar, textvariable=self.var_lang, width=12, state="readonly")
        self.cmb_lang.pack(side="left", padx=4)
        self.cmb_lang.bind("<<ComboboxSelected>>", lambda e: self._on_lang_change())
        self.var_active = tk.BooleanVar(value=True)
        ttk.Checkbutton(langbar, text="이 언어 사용", variable=self.var_active,
                        command=self._toggle_active).pack(side="left", padx=8)
        ttk.Button(langbar, text="언어 추가", command=self._add_language).pack(side="left", padx=2)
        ttk.Button(langbar, text="언어 삭제", command=self._remove_language).pack(side="left", padx=2)
        ttk.Separator(langbar, orient="vertical").pack(side="left", fill="y", padx=8)
        ttk.Button(langbar, text="가져오기", command=self._import).pack(side="left", padx=2)
        ttk.Button(langbar, text="내보내기", command=self._export).pack(side="left", padx=2)

        # ---- 본문: 좌 목록 / 우 편집 ----
        body = ttk.Frame(parent, padding=(10, 6))
        body.pack(fill="both", expand=True)

        left = ttk.Frame(body)
        left.pack(side="left", fill="both", expand=True)
        cols = ("abbr", "note")
        self.tree = ttk.Treeview(left, columns=cols, show="headings", selectmode="browse")
        self.tree.heading("abbr", text="약어")
        self.tree.heading("note", text="설명")
        self.tree.column("abbr", width=140)
        self.tree.column("note", width=180)
        self.tree.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        sb.pack(side="left", fill="y")
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.bind("<<TreeviewSelect>>", self._on_select)

        right = ttk.Frame(body, padding=(12, 0))
        right.pack(side="left", fill="both", expand=True)
        ttk.Label(right, text="약어").pack(anchor="w")
        self.ent_abbr = ttk.Entry(right)
        self.ent_abbr.pack(fill="x", pady=(0, 6))
        ttk.Label(right, text="설명 (선택)").pack(anchor="w")
        self.ent_note = ttk.Entry(right)
        self.ent_note.pack(fill="x", pady=(0, 6))
        ttk.Label(right, text="확장 텍스트").pack(anchor="w")
        # tk.Text는 ttk 위젯과 달리 TkDefaultFont를 따르지 않고 자체 기본 폰트를 쓰므로
        # (Windows 한글 환경에서 굴림으로 보임), 앱 전역에 적용한 기본 폰트를 그대로
        # 가져와 명시적으로 지정해야 나머지 UI와 글꼴이 일치한다.
        default_font = tkfont.nametofont("TkDefaultFont")
        self.txt = tk.Text(right, height=10, wrap="word",
                            font=(default_font.actual("family"), default_font.actual("size")))
        self.txt.pack(fill="both", expand=True, pady=(0, 6))
        for w in (self.ent_abbr, self.ent_note, self.txt):
            w.bind("<KeyRelease>", self._mark_dirty)
        hint = ("동적 확장: {date} {date:%Y년 %m월 %d일} {time} {clipboard} {cursor} {nl}\n"
                "팁: 약어는 ;addr, /sig 처럼 기호로 시작하면 오작동이 적습니다.")
        ttk.Label(right, text=hint, foreground="#666", justify="left").pack(anchor="w", pady=(0, 6))
        btns = ttk.Frame(right)
        btns.pack(fill="x")
        ttk.Button(btns, text="새 항목", command=self._new).pack(side="left")
        ttk.Button(btns, text="저장", command=self._save_snippet).pack(side="left", padx=4)
        ttk.Button(btns, text="삭제", command=self._delete).pack(side="left")

    def _build_settings_tab(self, parent):
        frame = ttk.Frame(parent, padding=(20, 20))
        frame.pack(fill="both", expand=True)

        ttk.Label(frame, text="일반", font=("", 10, "bold")).pack(anchor="w", pady=(0, 8))

        self.var_enabled = tk.BooleanVar(value=self.store.settings.get("enabled", True))
        ttk.Checkbutton(frame, text="대치 켜기", variable=self.var_enabled,
                        command=lambda: self._set_setting("enabled", self.var_enabled.get())
                        ).pack(anchor="w", pady=2)

        self.var_case = tk.BooleanVar(value=self.store.settings.get("match_case", True))
        ttk.Checkbutton(frame, text="대소문자 구분", variable=self.var_case,
                        command=self._toggle_match_case).pack(anchor="w", pady=2)

        trigger_row = ttk.Frame(frame)
        trigger_row.pack(anchor="w", pady=2)
        ttk.Label(trigger_row, text="트리거:").pack(side="left")
        self.var_mode = tk.StringVar(value=self.store.settings.get("trigger_mode", "instant"))
        mode = ttk.Combobox(trigger_row, textvariable=self.var_mode, width=10, state="readonly",
                            values=["instant", "delimiter"])
        mode.pack(side="left", padx=(6, 0))
        mode.bind("<<ComboboxSelected>>", lambda e: self._set_setting("trigger_mode", self.var_mode.get()))

        ttk.Separator(frame, orient="horizontal").pack(fill="x", pady=16)

        ttk.Label(frame, text="시스템", font=("", 10, "bold")).pack(anchor="w", pady=(0, 8))
        self.var_autostart = tk.BooleanVar(value=autostart.is_enabled())
        ttk.Checkbutton(frame, text="Windows 시작과 동시에 실행", variable=self.var_autostart,
                        command=self._toggle_autostart).pack(anchor="w", pady=2)

        ttk.Separator(frame, orient="horizontal").pack(fill="x", pady=16)
        ttk.Button(frame, text="프로그램 종료", command=self._quit_app).pack(anchor="w")

    def _build_help_tab(self, parent):
        frame = ttk.Frame(parent, padding=(16, 16))
        frame.pack(fill="both", expand=True)

        default_font = tkfont.nametofont("TkDefaultFont")
        txt = tk.Text(frame, wrap="word", relief="flat", padx=6, pady=6,
                      font=(default_font.actual("family"), default_font.actual("size")))
        sb = ttk.Scrollbar(frame, orient="vertical", command=txt.yview)
        txt.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        txt.pack(side="left", fill="both", expand=True)

        txt.insert("end", HELP_TEXT_KO + "\n\n" + ("─" * 44) + "\n\n" + HELP_TEXT_EN)
        txt.configure(state="disabled")  # 읽기 전용 안내문

    def _toggle_autostart(self):
        try:
            autostart.set_enabled(self.var_autostart.get())
        except OSError as e:
            self.var_autostart.set(autostart.is_enabled())  # 실패 시 실제 상태로 되돌림
            messagebox.showerror("설정 실패", f"시작 프로그램 등록에 실패했습니다:\n{e}", parent=self.win)

    def _sync_from_store(self):
        """트레이 등 외부 변경 이후 창을 다시 보일 때 위젯 값을 store/시스템 상태와 맞춘다."""
        self.var_enabled.set(self.store.settings.get("enabled", True))
        self.var_case.set(self.store.settings.get("match_case", True))
        self.var_mode.set(self.store.settings.get("trigger_mode", "instant"))
        self.var_autostart.set(autostart.is_enabled())
        if self.cur_lang:
            self.var_active.set(self.cur_lang in self.store.active_languages())

    def _set_setting(self, key, value):
        """체크박스/콤보박스는 자신의 설정 키만 저장한다(다른 값을 덮어쓰지 않음)."""
        try:
            self.store.set_setting(key, value)
        except OSError as e:
            self._sync_from_store()  # 실제 저장된 값으로 위젯을 되돌림(반영 안 된 값이 보이지 않게)
            messagebox.showerror("저장 실패", f"설정을 저장하지 못했습니다:\n{e}", parent=self.win)
            return
        if self.on_change:
            self.on_change()

    def _toggle_match_case(self):
        """대소문자 구분을 끄기 전에, 대소문자만 다른 약어가 이미 있는지 확인한다.
        끈 상태에서는 엔진이 casefold 기준으로 매칭하므로, 그런 약어가 있으면 하나만
        실제로 동작하게 되어 혼란스럽다 — 충돌이 있으면 끄지 못하게 막는다."""
        if not self.var_case.get():  # 사용자가 "끄기"로 바꾸려는 시도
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
                self.var_case.set(True)  # 체크 상태를 원래대로(켜짐) 되돌림
                return
        self._set_setting("match_case", self.var_case.get())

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

    # ---------------- 언어 동작 ----------------
    def _on_lang_change(self, skip_dirty_check=False):
        new_lang = self.var_lang.get() or (self.store.languages()[0] if self.store.languages() else None)
        if new_lang == self.cur_lang:
            return
        if not skip_dirty_check and not self._confirm_discard_if_dirty():
            self.var_lang.set(self.cur_lang or "")
            return
        self.cur_lang = new_lang
        self.var_active.set(self.cur_lang in self.store.active_languages())
        self._new(skip_dirty_check=True)
        self._refresh()

    def _toggle_active(self):
        if not self.cur_lang:
            return
        try:
            self.store.set_language_active(self.cur_lang, self.var_active.get())
        except OSError as e:
            messagebox.showerror("저장 실패", f"설정을 저장하지 못했습니다:\n{e}", parent=self.win)
            self.var_active.set(self.cur_lang in self.store.active_languages())
            return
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
        langs = self.store.languages()
        self.cmb_lang["values"] = langs
        self.var_lang.set(lang.strip())
        self._on_lang_change()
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
            self.cmb_lang["values"] = langs
            self.cur_lang = None  # 삭제된 언어이므로 dirty 체크 없이 강제 전환
            self.var_lang.set(langs[0] if langs else "")
            self._on_lang_change(skip_dirty_check=True)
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
    def _refresh(self):
        for i in self.tree.get_children():
            self.tree.delete(i)
        if not self.cur_lang:
            return
        for s in self.store.all(self.cur_lang):
            try:
                self.tree.insert("", "end", iid=s["abbr"], values=(s["abbr"], s.get("note", "")))
            except tk.TclError:
                pass  # 방어적 처리: 데이터 계층에서 중복을 막지만 만약을 대비

    def _on_select(self, _evt=None):
        sel = self.tree.selection()
        if not sel or not self.cur_lang:
            return
        abbr = sel[0]
        if abbr == self.editing_abbr:
            return
        if not self._confirm_discard_if_dirty():
            if self.editing_abbr:
                self.tree.selection_set(self.editing_abbr)
            else:
                self.tree.selection_remove(self.tree.selection())
            return
        item = next((s for s in self.store.all(self.cur_lang) if s["abbr"] == abbr), None)
        if not item:
            return
        self.editing_abbr = abbr
        self.ent_abbr.delete(0, "end"); self.ent_abbr.insert(0, item["abbr"])
        self.ent_note.delete(0, "end"); self.ent_note.insert(0, item.get("note", ""))
        self.txt.delete("1.0", "end"); self.txt.insert("1.0", item["text"])
        self.dirty = False

    def _new(self, skip_dirty_check=False):
        if not skip_dirty_check and not self._confirm_discard_if_dirty():
            return
        self.editing_abbr = None
        if self.tree.selection():
            self.tree.selection_remove(self.tree.selection())
        self.ent_abbr.delete(0, "end")
        self.ent_note.delete(0, "end")
        self.txt.delete("1.0", "end")
        self.dirty = False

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
        self._refresh()
        self.tree.selection_set(abbr)
        if self.on_change:
            self.on_change()
        return True

    def _delete(self):
        target = self.editing_abbr
        if not target:
            sel = self.tree.selection()
            if not sel:
                return
            target = sel[0]
        if messagebox.askyesno("삭제 확인", f"'{target}' 항목을 삭제할까요?", parent=self.win):
            try:
                self.store.delete(self.cur_lang, target)
            except OSError as e:
                messagebox.showerror("삭제 실패", f"삭제하지 못했습니다:\n{e}", parent=self.win)
                return
            self.dirty = False
            self._new(skip_dirty_check=True)
            self._refresh()
            if self.on_change:
                self.on_change()

    def _on_close(self):
        # 창을 닫으면 종료가 아니라 트레이로 최소화 (텍스트 대치는 계속 동작, 편집 내용도 유지됨)
        self.win.withdraw()

    def _quit_app(self):
        if messagebox.askyesno("프로그램 종료",
                               "Text Expander를 완전히 종료할까요?\n"
                               "종료하면 텍스트 대치가 더 이상 동작하지 않습니다.",
                               parent=self.win):
            if self.on_quit:
                self.on_quit()
