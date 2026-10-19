# -*- coding: utf-8 -*-
"""프린터 줄의 [시험] — 그 줄의 정보를 찍은 한 장.

같은 기종이 여러 대면(EPSON … / EPSON … (1 복사)) 어느 것이 포토카드 용지이고 어느 것이 A4 인지 화면만으로는 모른다.
줄마다 [시험]을 누르면 그 프린터에서 이 한 장이 나온다 — 나온 종이에 줄 이름 · 윈도우 프린터 이름 · 별칭 · 용지 ·
포트 · PC 가 적혀 있으니, 종이를 보고 별칭과 [속성]을 맞추면 된다. 그 줄의 속성(용지)으로 찍으므로, 꽂힌 용지와
설정이 다르면 종이에서 바로 보인다 (잘리거나 작게 나온다).

lines() 는 순수 로직, render() 는 PIL 로 그린다 (win32 없이 시험할 수 있다).
"""
import os

from . import aliases, routing

DPI = 300
FALLBACK_PAPER_MM = (105.0, 148.0)   # 용지를 모를 때 (A6)


def _mm_text(paper):
    return f"{float(paper['width_mm']):g}×{float(paper['height_mm']):g}mm"


def lines(info):
    """(제목, [(항목, 값), …]) — 값이 없는 항목(별칭 없음 등)은 넣지 않는다.

    info: {printer, alias(별칭 칸 글자), index(0부터), paper(dict|None), custom(속성으로 정함), same_size([줄 이름]),
           port, host, central, version, time, unsaved}
    """
    names = aliases.names_of(info.get("alias") or "")
    printer = info.get("printer") or ""
    title = names[0] if names else printer
    out = []
    if info.get("unsaved"):   # 맨 위에 — 작은 용지에서 아래 줄은 잘릴 수 있다
        out.append(("주의", "아직 [저장]하지 않은 값입니다"))
    index = int(info.get("index") or 0)
    out.append(("줄", f"{index + 1}번째 줄" + (" (기본 프린터)" if index == 0 else "")))
    out.append(("윈도우 프린터", printer))
    if names:
        out.append(("별칭", names[0]))
        if names[1:]:
            out.append(("다른 이름", ", ".join(names[1:])))
    paper = info.get("paper")
    if paper:
        name = str(paper.get("name") or "").strip()
        what = f"{name} ({_mm_text(paper)})" if name else _mm_text(paper)
        out.append(("용지", what + (" — 속성에서 정함" if info.get("custom") else " — 윈도우 기본 설정 (속성 안 정함)")))
        if info.get("custom"):
            out.append(("크기로 고를 때", f"{_mm_text(paper)} 요청 → 이 줄"))
            same = info.get("same_size") or []
            if same:
                out.append(("같은 크기 줄", ", ".join(same) + " (이름으로 가름)"))
    else:
        out.append(("용지", "알 수 없음 — 드라이버가 답하지 않음"))
    if info.get("port"):
        out.append(("포트", info["port"]))
    if info.get("host"):
        out.append(("PC", info["host"]))
    if info.get("central"):
        out.append(("중앙제어", info["central"]))
    return title, out


def same_size_rows(rows, row_index):
    """같은 용지로 속성을 정해 둔 다른 줄 이름들."""
    me = rows[row_index]
    paper = me.get("paper") if me.get("devmode") else None
    if not paper:
        return []
    return [aliases.row_name(r) for i, r in enumerate(rows)
            if i != row_index and r.get("printer") and routing._fits(r, paper.get("width_mm"), paper.get("height_mm"))]


def _font(size):
    for candidate in ("C:/Windows/Fonts/malgunbd.ttf", "C:/Windows/Fonts/malgun.ttf", "C:/Windows/Fonts/arial.ttf"):
        if os.path.exists(candidate):
            from PIL import ImageFont

            return ImageFont.truetype(candidate, size)
    from PIL import ImageFont

    return ImageFont.load_default()


def _wrap(draw, text, font, width):
    """글자 단위로 줄을 나눈다 (한글은 띄어쓰기가 적다)."""
    out, line = [], ""
    for ch in str(text):
        if draw.textlength(line + ch, font=font) > width and line:
            out.append(line)
            line = ch.lstrip()
        else:
            line += ch
    if line:
        out.append(line)
    return out or [""]


def render(info):
    """그 줄의 용지 크기(세로)로 정보 한 장을 그린다. PIL Image."""
    from PIL import Image, ImageDraw

    paper = info.get("paper") or {}
    try:
        short, long_ = sorted((float(paper["width_mm"]), float(paper["height_mm"])))
    except (KeyError, TypeError, ValueError):
        short, long_ = FALLBACK_PAPER_MM
    w, h = int(short / 25.4 * DPI), int(long_ / 25.4 * DPI)
    img = Image.new("RGB", (w, h), "white")
    draw = ImageDraw.Draw(img)
    margin = int(w * 0.07)
    inner = w - margin * 2
    draw.rectangle([margin // 2, margin // 2, w - margin // 2, h - margin // 2], outline="#888888", width=max(2, w // 400))

    title, rows = lines(info)
    y = margin
    size = int(w * 0.11)
    while size > 20 and draw.textlength(title, font=_font(size)) > inner:
        size -= 4
    draw.text((margin, y), title, fill="black", font=_font(size))
    y += int(size * 1.35)
    draw.line([margin, y, w - margin, y], fill="#cccccc", width=max(2, w // 500))
    y += int(w * 0.03)

    # 4×6 처럼 작은 용지는 글자를 조금 줄인다 — 항목이 꼬리말까지 내려가지 않게
    unit = w * (0.038 if long_ < 200 else 0.045)
    label_font, value_font = _font(int(unit * 0.72)), _font(int(unit))
    footer_font = _font(int(w * 0.026))
    footer_top = h - margin - int(w * 0.05)
    for label, value in rows:
        parts = _wrap(draw, value, value_font, inner)
        needed = int(unit * 0.95) + int(unit * 1.3) * len(parts)
        if y + needed > footer_top:
            draw.text((margin, y), "…", fill="#777777", font=label_font)
            break
        draw.text((margin, y), label, fill="#777777", font=label_font)
        y += int(unit * 0.95)
        for part in parts:
            draw.text((margin, y), part, fill="black", font=value_font)
            y += int(unit * 1.3)
        y += int(unit * 0.4)

    footer = f"프린터 줄 시험 · CoreDotPrinter {info.get('version', '')} · {info.get('time', '')}".strip()
    draw.text((margin, footer_top + int(w * 0.012)), footer, fill="#999999", font=footer_font)
    return img
