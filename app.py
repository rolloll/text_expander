"""Brevia 메인 실행 파일.

구성
----
- 메인 스레드: Tkinter root (숨김 상태로 상주, 설정 창을 띄우는 용도)
- keyboard/mouse 후크: engine 내부에서 별도 스레드로 동작
- pystray 트레이 아이콘: 별도 스레드(run_detached)

트레이 메뉴 콜백은 pystray 스레드에서 실행되므로, GUI 조작은
root.after()로 메인 스레드에 넘겨서 수행한다.
"""
import ctypes
import sys
import threading
import tkinter as tk
import tkinter.font as tkfont
from tkinter import messagebox

from PIL import Image, ImageDraw
import pystray
import keyboard

from store import Store
from engine import Engine
from gui import SettingsWindow
from overlays import CommandPalette, HudToast
import theme
import updater

PALETTE_HOTKEY = "ctrl+;"

try:
    from _version import __version__
except ImportError:
    __version__ = None  # 아직 빌드된 적 없는 소스 실행 상태 — 업데이트 확인은 건너뜀

DEFAULT_FONT_FAMILY = theme.FONT_FAMILY
_NAMED_FONTS = (
    "TkDefaultFont", "TkTextFont", "TkFixedFont", "TkMenuFont",
    "TkHeadingFont", "TkCaptionFont", "TkSmallCaptionFont",
    "TkIconFont", "TkTooltipFont",
)


def _apply_default_font(root):
    """Tk 네임드 폰트를 전부 기본 폰트(theme.FONT_FAMILY)로 바꾼다.

    ttk 위젯, 일반 tk 위젯(Text 등), messagebox/simpledialog 창까지 전부 이
    네임드 폰트들을 참조하므로, 여기서 한 번만 바꾸면 이 root에서 만들어지는
    모든 창에 개별 위젯 설정 없이 일관되게 적용된다."""
    for name in _NAMED_FONTS:
        try:
            tkfont.nametofont(name).configure(family=DEFAULT_FONT_FAMILY)
        except tk.TclError:
            pass

# Global\ 을 사용해 같은 컴퓨터의 다른 원격 데스크톱/터미널 세션에서 실행해도
# 중복 인스턴스를 막는다 (Local\ 은 현재 세션에만 적용되어, exe 옆 공유 JSON 파일을
# RDP 세션별로 따로 열게 되는 문제가 있었다).
MUTEX_NAME = "Global\\Feelyeon.Brevia.SingleInstance"
ERROR_ALREADY_EXISTS = 183

kernel32 = ctypes.windll.kernel32
user32 = ctypes.windll.user32
kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
kernel32.CreateMutexW.restype = ctypes.c_void_p
kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
kernel32.CloseHandle.restype = ctypes.c_bool


def notify_error(message):
    """어느 스레드에서나(트레이 콜백 포함) 안전하게 오류를 알리는 팝업."""
    user32.MessageBoxW(0, message, "Brevia", 0x10)  # MB_ICONERROR


def _acquire_single_instance():
    """이미 실행 중이면 알리고 False를 반환한다 (Store/Engine/훅을 아예 만들지 않아
    JSON 동시 쓰기, 중복 키보드 후크 등 P0급 충돌을 원천 차단)."""
    mutex = kernel32.CreateMutexW(None, False, MUTEX_NAME)
    if not mutex:
        # 뮤텍스 자체를 만들 수 없으면 중복 실행 여부를 확인할 방법이 없다 —
        # 확인 없이 계속 진행하는 것은 안전하지 않으므로 fail-closed로 종료한다.
        notify_error(
            f"중복 실행 방지 장치를 초기화하지 못해 시작할 수 없습니다.\n"
            f"(GetLastError={kernel32.GetLastError()})")
        return False
    if kernel32.GetLastError() == ERROR_ALREADY_EXISTS:
        kernel32.CloseHandle(mutex)  # 이 프로세스에서는 쓸 일이 없는 핸들이므로 즉시 반환
        user32.MessageBoxW(
            0,
            "Brevia가 이미 실행 중입니다.\n"
            "트레이(시계 옆 ∧ 화살표)에서 아이콘을 찾아 사용하세요.",
            "Brevia", 0x40)  # MB_ICONINFORMATION
        return False
    return True


def make_icon_image(enabled=True):
    """트레이 아이콘 이미지를 그린다 (외부 파일 불필요). 디자인 시스템의 포인트
    색(theme.ACCENT)을 그대로 써서 창 UI와 톤을 맞춘다."""
    size = 64
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    bg = theme.ACCENT if enabled else theme.MUTED_45  # 켜짐=포인트색, 꺼짐=회색
    d.rounded_rectangle([4, 4, size - 4, size - 4], radius=10, fill=bg)
    theme.draw_b_mark(d, fg="white", cutout=bg)
    return img


class App:
    def __init__(self):
        self.store = Store()
        if self.store.load_warnings:
            notify_error(
                "데이터 파일을 불러오는 중 일부 문제를 자동으로 복구했습니다:\n\n"
                + "\n".join(f"- {w}" for w in self.store.load_warnings[:8])
                + ("\n..." if len(self.store.load_warnings) > 8 else "")
            )
        self.engine = Engine(self.store, on_expand=self._on_expand)

        # Tkinter root (숨김). 실제 UI는 SettingsWindow(메인 창)이 담당.
        self.root = tk.Tk()
        _apply_default_font(self.root)
        self.root.withdraw()
        self.hud = HudToast(self.root)
        self.palette = CommandPalette(self.root, self.store, self.engine)
        self.settings_win = SettingsWindow(
            self.root, self.store,
            on_change=self._on_change,
            on_quit=self._quit_from_ui,
            on_open_palette=self.palette.toggle,
        )
        self._palette_hotkey_handle = None

        self.icon = None

    def _on_change(self):
        # 설정/스니펫이 바뀌면 엔진은 store를 실시간 참조하므로 별도 처리 불필요.
        # 아이콘 색만 갱신.
        self._update_icon()

    # ---------- 트레이 메뉴 액션 (pystray 스레드에서 호출됨) ----------
    def _open_settings(self, icon=None, item=None):
        self.root.after(0, self.settings_win.open)

    def _toggle_enabled(self, icon=None, item=None):
        new = not self.store.settings.get("enabled", True)
        try:
            self.store.set_setting("enabled", new)
        except OSError as e:
            notify_error(f"설정을 저장하지 못했습니다:\n{e}")
            return
        self._update_icon()
        # 설정 창이 열려 있으면 체크박스도 즉시 동기화 (트레이/GUI 상태 불일치 방지)
        self.root.after(0, self.settings_win.refresh_if_open)

    def _is_enabled(self, item=None):
        return self.store.settings.get("enabled", True)

    def _unregister_palette_hotkey(self):
        if self._palette_hotkey_handle is not None:
            try:
                keyboard.remove_hotkey(self._palette_hotkey_handle)
            except (KeyError, ValueError):
                pass
            self._palette_hotkey_handle = None

    def _quit(self, icon=None, item=None):
        self._unregister_palette_hotkey()
        self.engine.stop()
        if self.icon:
            self.icon.stop()
        self.root.after(0, self.root.destroy)

    def _quit_from_ui(self):
        """메인 창의 '종료' 버튼에서 호출 (이미 메인 스레드)."""
        self._unregister_palette_hotkey()
        self.engine.stop()
        if self.icon:
            self.icon.stop()
        self.root.destroy()

    def _update_icon(self):
        if self.icon:
            self.icon.icon = make_icon_image(self.store.settings.get("enabled", True))

    def _on_expand(self, abbr, expanded_text):
        """Engine이 확장(팔레트 삽입 포함)을 마칠 때마다 부르는 콜백 — 별도
        스레드에서 호출되므로 HudToast.show가 알아서 메인 스레드로 넘긴다."""
        self.hud.show(abbr, expanded_text)

    # ---------- 자동 업데이트 ----------
    def _check_for_updates(self):
        """GitHub의 최신 릴리스를 백그라운드에서 확인한다. 네트워크 실패는
        updater.py 안에서 이미 조용히 삼켜지므로 여기서는 신경 쓰지 않는다."""
        updater.check_for_update_async(__version__, self._on_update_available)

    def _on_update_available(self, info):
        # check_for_update_async의 콜백은 백그라운드 스레드에서 불리므로, Tk 위젯을
        # 다루는 나머지 작업은 반드시 메인 스레드로 넘겨야 한다.
        self.root.after(0, lambda: self._prompt_update(info))

    def _prompt_update(self, info):
        unsaved_note = ""
        if self.settings_win.win is not None and getattr(self.settings_win, "dirty", False):
            unsaved_note = "\n\n주의: 설정 창에 저장하지 않은 편집 내용이 있으면 사라집니다."
        if not messagebox.askyesno(
                "업데이트 확인",
                f"새 버전 {info['tag']}이(가) 있습니다. (현재: v{__version__})\n"
                "지금 다운로드해서 업데이트할까요?" + unsaved_note):
            return
        threading.Thread(target=self._do_update, args=(info,), daemon=True).start()

    def _do_update(self, info):
        """백그라운드 스레드에서 다운로드 + 교체 스크립트 예약까지 수행한 뒤,
        성공하면 메인 스레드에 앱 종료를 요청한다(실제 파일 교체는 이 프로세스가
        완전히 끝난 뒤 별도 스크립트가 수행 — updater.download_and_apply 참고)."""
        try:
            applied = updater.download_and_apply(info["url"])
        except Exception as e:
            self.root.after(0, lambda: notify_error(f"업데이트 다운로드에 실패했습니다:\n{e}"))
            return
        if applied:
            self.root.after(0, self._quit)
        else:
            self.root.after(0, lambda: notify_error(
                "소스에서 직접 실행 중이라 자동 업데이트(실행 파일 교체)를 적용할 수 없습니다."))

    def _build_menu(self):
        return pystray.Menu(
            pystray.MenuItem("설정 열기", self._open_settings, default=True),
            pystray.MenuItem("대치 켜기", self._toggle_enabled,
                             checked=self._is_enabled),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("종료", self._quit),
        )

    def _register_palette_hotkey(self):
        """전역 단축키(기본 Ctrl+;)로 어디서든 커맨드 팔레트를 열 수 있게 한다.
        Engine의 keyboard.hook()과는 독립된 keyboard 라이브러리 자체의 핫키
        기능이라 서로 간섭하지 않는다. 콜백은 keyboard 라이브러리의 처리
        스레드에서 불리므로 root.after로 메인 스레드에 넘긴다."""
        try:
            self._palette_hotkey_handle = keyboard.add_hotkey(
                PALETTE_HOTKEY, lambda: self.root.after(0, self.palette.toggle))
        except Exception as e:
            print(f"[app] 커맨드 팔레트 단축키({PALETTE_HOTKEY}) 등록 실패: {e}")

    def run(self):
        # 엔진 후크 시작
        self.engine.start()
        self._register_palette_hotkey()

        # 트레이 아이콘 (별도 스레드)
        self.icon = pystray.Icon(
            "brevia",
            icon=make_icon_image(self.store.settings.get("enabled", True)),
            title="Brevia",
            menu=self._build_menu(),
        )
        self.icon.run_detached()

        # 시작하자마자 메인 창을 띄운다 (Breevy처럼 독립 창).
        self.root.after(0, self.settings_win.open)

        # 업데이트 확인은 몇 초 늦춰서 시작 속도에 영향을 주지 않게 한다.
        self.root.after(4000, self._check_for_updates)

        # 메인 스레드에서 Tkinter 루프
        try:
            self.root.mainloop()
        except KeyboardInterrupt:
            self._quit()


if __name__ == "__main__":
    try:
        if not _acquire_single_instance():
            sys.exit(0)
        App().run()
    except Exception as e:
        import traceback
        traceback.print_exc()
        sys.exit(1)
