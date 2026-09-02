"""Brevia 디자인 시스템 색상/폰트 상수.

목업(Brevia UI mockup)에서 그대로 가져온 값들 — 여러 모듈(app.py의 트레이 아이콘,
gui.py의 위젯 스타일)이 같은 값을 쓰도록 한 곳에 모아둔다. 색상표를 바꿀 일이 있으면
여기 한 곳만 고치면 된다.
"""

BG = "#f3f2f2"           # 창 배경 (연한 오프화이트)
FG = "#201e1d"           # 기본 텍스트 · 보더 (거의 검정)
ACCENT = "#ec3013"       # 포인트 색(주황-빨강) — 강조 배경, 토글 on, 포커스
ACCENT_DARK = "#c22a10"  # 포인트 색 글자용(약어, 링크 등 — 배경에 얹지 않고 텍스트로 쓸 때)
WHITE = "#ffffff"
ROW_SELECT_BG = "#f8ece9"   # color-mix(#ec3013 9%, #f3f2f2) 근사
ROW_HOVER_BG = "#faeeec"    # color-mix(#ec3013 12~14%, #f3f2f2) 근사
SECTION_BG = "#eae9e9"      # 스니펫 편집 패널 등 살짝 어두운 배경

FONT_FAMILY = "Segoe UI"       # 목업의 Archivo 대체 — Windows 기본 UI 폰트(준굵기 지원)
FONT_FAMILY_KO = "맑은 고딕"    # 한글 폴백(Segoe UI엔 한글 글리프가 없어 OS가 자동 대체하지만,
                                # 위젯 폰트를 명시적으로 지정해야 하는 곳에서 씀)
FONT_FAMILY_MONO = "Consolas"  # 목업의 ui-monospace/Menlo 대체 — 약어·경로·토큰 표시용


def mix(alpha, fg=(0x20, 0x1E, 0x1D), bg=(0xF3, 0xF2, 0xF2)):
    """CSS의 rgba(fg, alpha) over bg 결과를 Tk가 쓸 수 있는 불투명 hex로 미리 섞어
    반환한다. Tk 위젯 색상엔 알파 채널이 없으므로, 목업의 rgba(32,30,29,.NN) 값들은
    이 함수로 실제 RGB를 미리 계산해서 상수로 둔다."""
    r = round(fg[0] * alpha + bg[0] * (1 - alpha))
    g = round(fg[1] * alpha + bg[1] * (1 - alpha))
    b = round(fg[2] * alpha + bg[2] * (1 - alpha))
    return f"#{r:02x}{g:02x}{b:02x}"


MUTED_80 = mix(0.80)
MUTED_75 = mix(0.75)
MUTED_70 = mix(0.70)
MUTED_65 = mix(0.65)
MUTED_60 = mix(0.60)
MUTED_55 = mix(0.55)
MUTED_50 = mix(0.50)
MUTED_45 = mix(0.45)
MUTED_40 = mix(0.40)
MUTED_20 = mix(0.20)  # 얇은 구분선 (rgba(32,30,29,.18~.2) 대응)


def draw_b_mark(draw, fg="white", cutout=None, scale=1.0, ox=0, oy=0):
    """64x64 기준 좌표로 그려진 'B' 배지를 임의 크기/위치에 그린다(PIL ImageDraw 위에
    직접 그림). 트레이 아이콘(app.py)과 appicon.ico 생성 스크립트가 공유해서 쓴다.

    cutout: B 안쪽 두 구멍(counter)을 뚫을 색 — 보통 이 배지가 얹히는 배경색과 같아야
    실제로 '뚫린 것처럼' 보인다. 생략하면 구멍 없이 두 덩어리만 그린다(작은 크기에서
    구멍이 뭉개져 안 보일 때 쓰기 위한 옵션)."""
    def pt(x, y):
        return (ox + x * scale, oy + y * scale)

    def rect(x0, y0, x1, y1, **kw):
        draw.rectangle([pt(x0, y0), pt(x1, y1)], **kw)

    def rrect(x0, y0, x1, y1, radius, **kw):
        draw.rounded_rectangle([pt(x0, y0), pt(x1, y1)], radius=radius * scale, **kw)

    rect(20, 16, 28, 48, fill=fg)
    rrect(24, 16, 44, 31, 7, fill=fg)
    rrect(24, 31, 46, 48, 8, fill=fg)
    if cutout is not None:
        rrect(30, 19, 40, 28, 4, fill=cutout)
        rrect(30, 34, 42, 45, 5, fill=cutout)
