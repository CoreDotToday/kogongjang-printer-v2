# -*- coding: utf-8 -*-
"""프린터 줄 — GUI 프린터 설정의 한 줄 한 줄 (별칭, 프린터, 그 줄의 드라이버 속성).

첫 줄이 기본 프린터다 (요청에 printer가 없을 때 쓰인다). 한 PC에 종류가 다른 프린터가 여러 대 붙어 있으면
줄을 추가하고 별칭을 붙여, 사이트는 printer=라벨용 처럼 용도만 보낸다 — 실제 프린터 이름(PC마다 다를 수 있다,
'EPSON … (복사 1)' 등)은 PC의 설정에서 정한다.

줄마다 드라이버 속성(용지·방향 등)을 따로 가진다 — 프린터 종류마다 다르게, 같은 프린터라도 줄을 나눠
용지를 다르게 쓸 수 있다 (덩어리 처리는 devmode 모듈).

별칭 칸에는 쉼표로 **다른 이름**을 더 적을 수 있다 ('포토카드, card'). 첫 이름이 줄 이름이고, 뒤의 이름들은
키오스크 사이트가 보내는 종류 이름(kind)과 맞춰 보는 데 쓴다 (routing). 다른 이름은 여러 줄이 나눠 가져도 된다
('포토카드1, card' · '포토카드2, card' — 같은 용지라 번갈아 쓴다). 줄 이름(첫 이름)만 서로 달라야 한다.

외부 의존성이 없는 순수 로직이라 어디서든 테스트할 수 있다.
"""
import re

MAX_ALIAS_LENGTH = 60
MAX_ROWS = 6        # 프린터 줄 최대 수 (첫 줄 = 기본 프린터 포함) — 화면과 중앙의 [줄로 만들기] 가 같이 쓴다
_NAME_SEPARATORS = re.compile(r"[,，、]")


def _text(value):
    return value.strip() if isinstance(value, str) else ""


def _row(alias="", printer="", devmode=None, paper=None):
    devmode = devmode if isinstance(devmode, str) and devmode else None
    return {
        "alias": _text(alias),
        "printer": _text(printer),
        "devmode": devmode,
        "paper": paper if devmode and isinstance(paper, dict) else None,
    }


def normalize_rows(raw):
    """config의 printer_rows 값을 [{alias, printer, devmode, paper}]로 정리. 형식이 틀린 항목은 버린다.

    첫 줄은 기본 프린터라 별칭·프린터가 비어 있어도 남긴다. 나머지 줄은 프린터가 있어야 한다.
    """
    if not isinstance(raw, list):
        return []
    rows = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            continue
        row = _row(item.get("alias"), item.get("printer"), item.get("devmode"), item.get("paper"))
        if index == 0 or row["printer"]:
            rows.append(row)
    return rows


def load_rows(get):
    """설정에서 프린터 줄 목록을 읽는다. get은 config.get. 항상 첫 줄(기본 프린터)을 포함한다.

    첫 줄의 프린터는 기존 설정 키 `printer`가 기준이다 — 둘이 어긋나면(손으로 고친 config 등)
    `printer`를 따르고, 프린터가 바뀐 것이므로 그 줄의 속성은 버린다.
    """
    rows = normalize_rows(get("printer_rows"))
    printer = _text(get("printer", ""))
    if not rows:
        rows = [_row(printer=printer)]
    elif printer and rows[0]["printer"] != printer:
        rows[0] = _row(rows[0]["alias"], printer)
    return rows


def names_of(row_or_alias):
    """별칭 칸의 이름들 — 첫 이름이 줄 이름, 뒤는 다른 이름. 줄(dict)이나 별칭 글자를 받는다."""
    text = row_or_alias.get("alias", "") if isinstance(row_or_alias, dict) else row_or_alias
    return [n.strip() for n in _NAME_SEPARATORS.split(_text(text)) if n.strip()]


def primary_alias(row):
    """줄의 별칭(첫 이름). 다른 이름을 붙이기 전과 같은 값이다."""
    names = names_of(row)
    return names[0] if names else ""


def find_alias(name, rows):
    """별칭으로 줄 찾기 (대소문자 무시) — 줄 이름(첫 이름)이 먼저, 그다음 다른 이름. 없으면 None."""
    folded = _text(name).casefold()
    if not folded:
        return None
    for row in rows:
        if primary_alias(row).casefold() == folded:
            return row
    for row in rows:
        if folded in (n.casefold() for n in names_of(row)[1:]):
            return row
    return None


def first_row_for(printer, rows):
    """그 프린터를 쓰는 맨 위 줄. 없으면 None."""
    if not printer:
        return None
    for row in rows:
        if row["printer"] == printer:
            return row
    return None


def row_name(row):
    """줄의 이름 — 요청의 printer 값으로 이 줄을 가리킬 때 쓰는 말.

    별칭이 있으면 별칭, 없으면 Windows 프린터 이름 그대로다 ('EPSON L8050 Series (복사 1)' 등).
    별칭을 적지 않아도 프린터 이름으로 줄을 지정할 수 있다.
    """
    return primary_alias(row) or row["printer"]


def row_for_printer(printer, rows):
    """프린터 이름으로 온 요청에 쓸 줄 — 별칭 없는 줄(그 이름이 곧 줄 이름)이 우선, 없으면 맨 위 줄."""
    if not printer:
        return None
    for row in rows:
        if row["printer"] == printer and not primary_alias(row):
            return row
    return first_row_for(printer, rows)


def resolve(requested, rows):
    """요청의 printer 값 해석. (프린터 이름, 속성을 가져올 줄 또는 None, 쓰인 별칭 또는 None) 반환.

    - 비어 있음 → (None, None, None): 호출자가 기본 프린터(첫 줄)를 쓴다
    - 별칭 → 그 줄의 프린터와 속성
    - 그 밖 → 실제 프린터 이름으로 본다. 속성은 그 프린터의 별칭 없는 줄 것, 없으면 맨 위 줄의 것
    """
    name = _text(requested)
    if not name:
        return None, None, None
    row = find_alias(name, rows)
    if row:
        return row["printer"], row, primary_alias(row)
    return name, row_for_printer(name, rows), None


def describe_all(rows):
    """/printers 응답용 {줄 이름: {"printer": 프린터 이름, "custom_settings": 속성 지정 여부, "paper": 그 속성의 용지}}.

    줄 이름은 별칭, 별칭이 없으면 프린터 이름이다 — 그대로 요청의 printer 값으로 쓸 수 있다.
    custom_settings가 False면 그 줄은 Windows 기본 설정으로 인쇄되고 paper는 None이다
    (호출자가 드라이버에 물어 채운다).
    """
    return {
        row_name(row): {"printer": row["printer"], "custom_settings": bool(row["devmode"]), "paper": row["paper"]}
        for row in rows if row["printer"]
    }


def add_row(rows, printer, alias="", installed_printers=()):
    """그 프린터의 줄을 끝에 더한 새 목록 — 중앙의 [줄로 만들기]. 이미 줄이 있거나 꽉 찼으면 None.

    별칭은 중앙의 종류 이름(포토카드 …)을 붙여 본다 — 이 PC 가 혼자 뽑을 때도 그 이름으로 줄을 찾게. 다른 줄과 겹치면
    별칭 없이 (그 줄은 프린터 이름으로 불린다)."""
    printer = _text(printer)
    if not printer or any(r.get("printer") == printer for r in rows) or len(rows) >= MAX_ROWS:
        return None
    pairs = [(r.get("alias") or "", r.get("printer") or "") for r in rows if r.get("printer")]
    alias = _text(alias)[:MAX_ALIAS_LENGTH]
    if alias and validate(pairs + [(alias, printer)], installed_printers):
        alias = ""
    return [*rows, _row(alias, printer)]


def validate(pairs, installed_printers=()):
    """(별칭, 프린터) 목록 검증. 문제가 있으면 사용자에게 보여줄 메시지, 없으면 None.

    별칭은 비워도 된다 — 그 줄은 프린터 이름으로 불린다. 다만 줄 이름(별칭 또는 프린터 이름)은
    서로 달라야 하므로, 같은 프린터를 두 줄 이상 쓰려면 별칭으로 구분해야 한다.
    """
    installed = {p.casefold() for p in installed_printers}
    seen = set()
    for alias, printer in pairs:
        alias, printer = alias.strip(), printer.strip()
        if not printer:
            return f"'{alias}'에 연결할 프린터를 선택해주세요." if alias else "프린터를 선택해주세요."
        if len(alias) > MAX_ALIAS_LENGTH:
            return f"별칭은 {MAX_ALIAS_LENGTH}자 이내로 입력해주세요: {alias}"
        for one in names_of(alias):
            if one.casefold() in installed:
                return f"별칭이 실제 프린터 이름과 같습니다: {one}\n다른 이름을 써주세요."
        alias = names_of(alias)[0] if names_of(alias) else ""
        name = (alias or printer).casefold()
        if name in seen:
            if alias:
                return f"별칭이 중복됩니다: {alias}"
            return f"'{printer}' 줄이 이미 있습니다.\n같은 프린터를 한 줄 더 쓰려면 별칭을 적어 구분해주세요."
        seen.add(name)
    return None
