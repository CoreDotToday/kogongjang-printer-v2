# -*- coding: utf-8 -*-
"""키오스크 요청을 어느 프린터 줄로 — 중앙(2.2.4) 이 종류를 고르는 것과 같은 규칙.

1. 사이트가 보낸 **용지 크기**(width_mm·height_mm)와 같은 용지로 정해 둔 줄이 하나면 그 줄 (이름은 보조)
2. 같은 크기 줄이 둘 이상이면 **이름**(kind)으로 가른다 — 줄의 별칭과 그 뒤의 다른 이름들 ('포토카드, card')
3. 이름과 크기가 엇갈리면 **이름을 따르고 경고** — 줄의 용지 설정을 깜빡한 경우가 대부분이다
4. 크기를 안 보냈으면 이름, 이름도 모르면 **그림 비율**
5. 아무것도 안 보냈으면 첫 줄 (예전과 같다)

여러 줄이 같은 이름을 나눠 가지면('포토카드1, card' · '포토카드2, card') 그 줄들은 같은 용지라 번갈아 쓴다.
규칙은 중앙과 같은 시험표(tests/kind_rules.json)를 돌린다 — 중앙 저장소의 backend/tests/kind_rules.json 과 같다.
줄의 용지는 그 줄에 속성(드라이버 설정)을 정해 두었을 때만 안다 — 정하지 않은 줄은 크기로는 고르지 않는다.

외부 의존성이 없는 순수 로직이다.
"""
import unicodedata
from dataclasses import dataclass, field

from . import aliases

# 용지 크기를 같다고 볼 오차(mm, 짧은 쪽 · 긴 쪽 각각). 기종마다 '같은' 용지 크기가 조금씩 다르다 —
# 4×6 은 101.6×152.4, 10×15cm 는 100×150, 엽서(사진 프린터의 4×6 대응 용지)는 100×148. ±5mm 면 이들이 한 크기로 묶이고,
# A4(210×297) 와 Letter(216×279) 는 여전히 갈린다. 중앙과 코어닷프린트가 같은 값을 쓴다 (kind_rules.json)
PAPER_TOLERANCE_MM = 5.0
RATIO_TOLERANCE = 0.02
#: 옛 키오스크가 보내던 종류 — 아무것도 안 보낸 것으로 본다
LEGACY_NAMES = {"general", "vip"}


def _norm(text):
    """이름 비교용 — 맥 키오스크의 NFD 한글, 대소문자, 띄어쓰기를 가리지 않는다."""
    return unicodedata.normalize("NFC", str(text or "")).casefold().replace(" ", "")


def _mm(value):
    try:
        v = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    return v if v > 0 else None


def _pair(a, b):
    a, b = _mm(a), _mm(b)
    if not a or not b:
        return None
    return (min(a, b), max(a, b))


def _dims(w, h):
    return f"{float(w):g}×{float(h):g}mm"


def row_paper(row):
    """그 줄에 정해 둔 용지 (짧은 쪽, 긴 쪽) mm. 속성을 정하지 않았으면 None."""
    paper = row.get("paper") if row.get("devmode") else None
    if not isinstance(paper, dict):
        return None
    return _pair(paper.get("width_mm"), paper.get("height_mm"))


def _fits(row, w, h):
    have, want = row_paper(row), _pair(w, h)
    return bool(have and want and abs(have[0] - want[0]) <= PAPER_TOLERANCE_MM
                and abs(have[1] - want[1]) <= PAPER_TOLERANCE_MM)


def _ratio_fits(row, image_px):
    have = row_paper(row)
    want = _pair(image_px[0], image_px[1]) if image_px and len(image_px) == 2 else None
    return bool(have and want and abs(have[0] / have[1] - want[0] / want[1]) <= RATIO_TOLERANCE)


def _label(row):
    return aliases.row_name(row)


@dataclass
class Choice:
    """고른 줄들(같은 용지 — 번갈아 쓴다), 무엇으로 골랐나, 경고, 못 고른 이유."""

    rows: list = field(default_factory=list)
    how: str = ""          # name · paper · image · default
    warning: str = ""
    error: str = ""


def choose_rows(rows, name="", width_mm=None, height_mm=None, image_px=None):
    usable = [r for r in rows if r.get("printer")]
    text = str(name or "").strip()
    if text.lower() in LEGACY_NAMES:
        text = ""
    want = _norm(text)
    named = [r for r in usable if want and want in {_norm(n) for n in aliases.names_of(r)}]
    first = usable[:1]

    def one_group(cands):
        # 같은 크기 줄이 여럿 — 이름 없는 줄끼리면 같은 용지로 보고 번갈아 쓴다
        return len(cands) == 1 or all(not aliases.names_of(r) for r in cands)

    size = _pair(width_mm, height_mm)
    if size:
        sent = _dims(width_mm, height_mm)
        same = [r for r in usable if _fits(r, width_mm, height_mm)]
        if named:
            both = [r for r in named if r in same]
            if both:
                return Choice(both, "name")
            set_paper = [row_paper(r) for r in named if row_paper(r)]
            if not set_paper:   # 그 줄에 용지를 안 정해 두었다 — 엇갈렸다고 할 근거가 없다
                return Choice(named, "name")
            have = set_paper[0]
            found = f"크기로는 {', '.join(_label(r) for r in same)}" if same else "그 크기의 줄은 없음"
            return Choice(named, "name", warning=(
                f"이름 '{text}'({_label(named[0])} {_dims(*have)})와 보낸 용지 {sent} 가 엇갈립니다 ({found}) — "
                f"이름대로 {_label(named[0])} 로 보냅니다. 그 줄의 속성(용지)을 확인하세요"))
        if same:
            if one_group(same):
                return Choice(same, "paper")
            if first and first[0] in same:
                return Choice(first, "paper", warning=(
                    f"용지 {sent} 인 줄이 {', '.join(_label(r) for r in same)} 로 여럿이라 첫 줄로 보냅니다 — "
                    "키오스크가 보내는 이름(kind)을 줄 별칭 뒤에 붙이세요 (예: '포토카드, card')"))
            return Choice(error=(
                f"용지 {sent} 인 줄이 {', '.join(_label(r) for r in same)} 로 둘 이상입니다 — "
                "키오스크가 보내는 이름(kind)을 그 줄 별칭 뒤에 붙여야 가를 수 있습니다 (예: '스티커, sticker')"))
        if has_any_paper(usable):
            # 그 크기의 줄이 없고 이름도 없다 — 첫 줄 · 그림 비율로 보내면 다른 용지에 찍힌다 (정한 규칙: 못 정하면 거절).
            # 용지를 정해 둔 줄이 하나도 없으면 크기로 가를 근거가 없으니 예전처럼 아래로
            return Choice(error=(
                f"용지 {sent} 인 프린터 줄이 없습니다 — 줄의 속성(용지)과 다릅니다. 그 용지의 프린터를 줄에 넣거나 "
                "별칭 뒤에 키오스크가 보내는 이름을 붙이세요"))
    elif named:
        warning = ""
        have = row_paper(named[0])
        if image_px and have and not _ratio_fits(named[0], image_px):
            warning = (f"이름 '{text}'({_label(named[0])}) 인데 그림 {image_px[0]}×{image_px[1]} 은 그 줄 용지의 비율이 "
                       f"아닙니다 — 이름대로 {_label(named[0])} 로 보냅니다")
        return Choice(named, "name", warning=warning)

    if image_px:
        same = [r for r in usable if _ratio_fits(r, image_px)]
        if same and one_group(same):
            return Choice(same, "image")
    if not text and first:
        return Choice(first, "default")
    what = f"이름(kind) '{text}' 와 같은 줄이 없고" if text else "이름(kind)이 없고"
    by = f"용지 {_dims(width_mm, height_mm)} " if size else ""
    pic = f"그림 {image_px[0]}×{image_px[1]} " if image_px else ""
    return Choice(error=(f"{what} {by}{pic}로도 줄을 하나로 정할 수 없습니다 — 프린터 줄에 속성(용지)을 정하거나 "
                         "별칭 뒤에 키오스크가 보내는 이름을 붙이세요").replace("  ", " "))


def has_any_paper(rows):
    """용지를 정해 둔 줄이 하나라도 있나 — 하나도 없으면 크기로 고를 수 없으니 예전처럼 첫 줄로 간다."""
    return any(row_paper(r) for r in rows if r.get("printer"))


class RoundRobin:
    """같은 용지 줄 여럿을 번갈아 — 한 대만 계속 쓰지 않게."""

    def __init__(self):
        self._last = {}

    def pick(self, rows):
        if len(rows) <= 1:
            return rows[0] if rows else None
        key = tuple(_label(r) for r in rows)
        index = (self._last.get(key, -1) + 1) % len(rows)
        self._last[key] = index
        return rows[index]
