# -*- coding: utf-8 -*-
"""앱 화면 색 · 글꼴 · 버튼 모양 — 아이마음 관리자 화면(imaeum-kiosk-v2 의 app/admin/admin.css)과 같은 느낌 (1.0.2).

하늘색 바탕 위에 흰 둥근 카드, 보라 제목, 주황 주 버튼, 보라 테두리 보조 버튼(알약 모양), 상태 색(정상 초록 · 경고 주황 · 문제 빨강).
글꼴은 윈도우에 늘 있는 맑은 고딕 (관리자 화면의 SUITE 는 키오스크 PC 에 깔려 있지 않다).
customtkinter 를 이 파일에서 바로 읽지 않는다 — apply() 가 받은 ctk 모듈에 테마를 넣는다 (시험에서 가짜 모듈로도 import 되게).
"""

# ---- 색 (admin.css 의 --변수와 같은 값) ----
SKY = "#99d6ea"          # 바탕 하늘색 (--bg)
NAVY = "#00205b"
PURPLE = "#7d55c7"       # 제목 · 보조 버튼 테두리
PURPLE_HOVER = "#6a45b0"
ORANGE = "#ff9e1b"       # 주 버튼 · 판 알약
ORANGE_HOVER = "#f59210"
INK = "#1f2328"          # 본문 글자
MUTE = "#5b6470"         # 흐린 글자 (설명)
LINE = "#dcd3ee"         # 연보라 테두리
LAV = "#d9cdef"
LAV_SOFT = "#efe9f9"     # 버튼 위에 올렸을 때 · 미리보기 바탕
CARD = "#ffffff"
FIELD = "#ffffff"
FIELD_SOFT = "#faf8fe"   # 로그 창 바탕
DISABLED_TEXT = "#a9a3b8"

OK = "#0a7a3d"           # 정상 (글자)
OK_BG = "#e6f4ec"
OK_DOT = "#1f9d55"       # 정상 (점 · 램프)
WARN = "#8a5a00"         # 경고 (글자)
WARN_BG = "#fff6e8"
BAD = "#c62828"          # 문제 (글자 · 점)
BAD_BG = "#fdecec"
BAD_HOVER = "#fbe0e0"
NONE_BG = "#eceff3"

FONT = "맑은 고딕"

# ---- 크기 ----
CARD_RADIUS = 20
SECTION_RADIUS = 14
FIELD_RADIUS = 8
PILL = 999               # customtkinter 는 높이의 반으로 줄여 그린다 — 알약 모양

# ---- 버튼 모양 (CTkButton 에 **로 넘긴다) ----
#: 주 버튼 — 주황 바탕 · 흰 글자 ([▶ 시작] · [지금 바꾸기])
PRIMARY = dict(fg_color=ORANGE, hover_color=ORANGE_HOVER, text_color="#ffffff", text_color_disabled="#ffe2bd",
               border_width=0, corner_radius=PILL)
#: 보조 버튼 — 흰 바탕 · 보라 테두리 · 보라 글자 ([저장] · [속성] · [새로고침] 등)
SECONDARY = dict(fg_color=CARD, hover_color=LAV_SOFT, text_color=PURPLE, text_color_disabled=DISABLED_TEXT,
                 border_width=2, border_color=PURPLE, corner_radius=PILL)
#: 덜 눈에 띄는 버튼 — 연보라 테두리 ([시험] · [−] · 폴더 열기)
QUIET = dict(fg_color=CARD, hover_color=LAV_SOFT, text_color=MUTE, text_color_disabled=DISABLED_TEXT,
             border_width=1, border_color=LINE, corner_radius=PILL)
#: 지우기 · 멈추기 — 흰 바탕 · 빨간 테두리 · 빨간 글자 ([삭제] · [■ 중지])
DANGER = dict(fg_color=CARD, hover_color=BAD_HOVER, text_color=BAD, text_color_disabled=DISABLED_TEXT,
              border_width=2, border_color=BAD, corner_radius=PILL)

#: 프린터 연결 램프 · 상태 글자 색
LAMP = {True: OK_DOT, False: BAD, None: "#b8b3c4"}


def font(ctk, size=12, weight="normal", **kw):
    return ctk.CTkFont(family=FONT, size=size, weight=weight, **kw)


def card(ctk, parent, **kw):
    """흰 둥근 카드 (하늘색 바탕 위)."""
    opts = dict(fg_color=CARD, corner_radius=CARD_RADIUS, border_width=0)
    opts.update(kw)
    return ctk.CTkFrame(parent, **opts)


def section(ctk, parent, **kw):
    """카드 안의 묶음 — 흰 바탕 · 연보라 테두리."""
    opts = dict(fg_color=CARD, corner_radius=SECTION_RADIUS, border_width=1, border_color=LINE)
    opts.update(kw)
    return ctk.CTkFrame(parent, **opts)


def _pair(color):
    return [color, color]   # (밝은 모드, 어두운 모드) — 늘 밝은 모드로 쓴다


def apply(ctk):
    """밝은 모드 + 아이마음 색을 customtkinter 기본 테마에 넣는다 — 위젯을 만들기 전에 한 번."""
    ctk.set_appearance_mode("light")
    ctk.set_default_color_theme("blue")
    t = ctk.ThemeManager.theme
    t["CTk"]["fg_color"] = _pair(SKY)
    t["CTkToplevel"]["fg_color"] = _pair(SKY)
    t["CTkFrame"].update(corner_radius=SECTION_RADIUS, fg_color=_pair(CARD), top_fg_color=_pair(CARD),
                         border_color=_pair(LINE))
    t["CTkButton"].update(corner_radius=PILL, border_width=2, fg_color=_pair(CARD), hover_color=_pair(LAV_SOFT),
                          border_color=_pair(PURPLE), text_color=_pair(PURPLE), text_color_disabled=_pair(DISABLED_TEXT))
    t["CTkLabel"]["text_color"] = _pair(INK)
    t["CTkEntry"].update(corner_radius=FIELD_RADIUS, border_width=1, fg_color=_pair(FIELD), border_color=_pair(LINE),
                         text_color=_pair(INK), placeholder_text_color=_pair("#9aa1ab"))
    t["CTkCheckBox"].update(corner_radius=6, border_width=2, fg_color=_pair(PURPLE), border_color=_pair(PURPLE),
                            hover_color=_pair(PURPLE_HOVER), checkmark_color=_pair("#ffffff"), text_color=_pair(INK),
                            text_color_disabled=_pair(DISABLED_TEXT))
    t["CTkOptionMenu"].update(corner_radius=FIELD_RADIUS, fg_color=_pair(LAV_SOFT), button_color=_pair(LAV),
                              button_hover_color=_pair("#c9b8ea"), text_color=_pair(INK),
                              text_color_disabled=_pair(DISABLED_TEXT))
    t["CTkComboBox"].update(corner_radius=FIELD_RADIUS, border_width=1, fg_color=_pair(FIELD), border_color=_pair(LINE),
                            button_color=_pair(LAV), button_hover_color=_pair("#c9b8ea"), text_color=_pair(INK),
                            text_color_disabled=_pair(DISABLED_TEXT))
    t["CTkScrollbar"].update(button_color=_pair("#cfc4e6"), button_hover_color=_pair("#b9a8dd"))
    # 탭 — 관리자 화면 위쪽 탭처럼: 고른 탭은 흰 바탕, 나머지는 연보라 (글자는 둘 다 보라 — customtkinter 는 글자 색이 하나다)
    t["CTkSegmentedButton"].update(corner_radius=PILL, border_width=3, fg_color=_pair(LAV),
                                   selected_color=_pair(CARD), selected_hover_color=_pair(CARD),
                                   unselected_color=_pair(LAV), unselected_hover_color=_pair("#e6ddf6"),
                                   text_color=_pair(PURPLE), text_color_disabled=_pair(DISABLED_TEXT))
    t["CTkTextbox"].update(corner_radius=12, border_width=1, fg_color=_pair(FIELD_SOFT), border_color=_pair(LINE),
                           text_color=_pair(INK), scrollbar_button_color=_pair("#cfc4e6"),
                           scrollbar_button_hover_color=_pair("#b9a8dd"))
    t["CTkScrollableFrame"]["label_fg_color"] = _pair(LAV_SOFT)
    t["DropdownMenu"].update(fg_color=_pair(CARD), hover_color=_pair(LAV_SOFT), text_color=_pair(INK))
    for system in ("Windows", "macOS", "Linux"):
        if system in t.get("CTkFont", {}):
            t["CTkFont"][system]["family"] = FONT
