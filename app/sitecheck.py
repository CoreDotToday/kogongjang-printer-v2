# -*- coding: utf-8 -*-
"""사이트 인쇄 목록과 프린터 줄 견주기 — 첫 인쇄 전에 '맞는 줄이 없다' 를 안다.

키오스크 사이트는 `/print-manifest.json` 에 무엇을 어떤 용지로 뽑는지 적어 둔다 (어느 사이트나 같은 모양):

    {"version": 1, "site": "…", "outputs": [
      {"kind": "card", "label": "포토카드",   "paper": "4x6", "width_mm": 102, "height_mm": 152, "names": ["photo"]},
      {"kind": "plan", "label": "사업계획서", "paper": "A4",  "width_mm": 210, "height_mm": 297}]}

이 프로그램은 키오스크 탭의 URL 에서 그것을 읽어, 사이트가 실제로 보낼 요청(kind + 용지 크기)을 프린터 줄 고르기
규칙(routing)에 그대로 넣어 본다. 결과는 **알리기만** 한다 — 설정은 바꾸지 않는다 (프린터 설정의 표시와 로그,
중앙에 연결돼 있으면 중앙 로그 탭에도). 기종과 관계없이 줄의 별칭 · 다른 이름 · [속성] 용지만 본다.

parse · compare 는 순수 로직, fetch 는 표준 라이브러리 urllib 만 쓴다.
"""
import json
import urllib.parse
import urllib.request
from dataclasses import dataclass

from . import aliases, routing

MANIFEST_PATH = "/print-manifest.json"
FETCH_TIMEOUT = 5.0
MAX_BYTES = 64 * 1024
MAX_OUTPUTS = 20


def manifest_url(site_url):
    """키오스크 URL → 그 사이트의 인쇄 목록 주소. http(s) 가 아니면(file:// 등) None."""
    text = (site_url or "").strip()
    if not text:
        return None
    if "://" not in text:
        text = "http://" + text
    parts = urllib.parse.urlsplit(text)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        return None
    return f"{parts.scheme}://{parts.netloc}{MANIFEST_PATH}"


def _text(value, limit):
    return value.strip()[:limit] if isinstance(value, str) else ""


def _mm(value):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return None
    return v if 0 < v < 2000 else None


def parse(data):
    """인쇄 목록 JSON → [{kind, label, paper, width_mm, height_mm, names}]. 형식이 틀리면 ValueError.

    모르는 칸은 버리고, 칸이 빠진 출력물(크기 없음 등)은 건너뛴다 — 사이트가 늘려 가도 이 프로그램이 깨지지 않게.
    """
    if isinstance(data, (bytes, str)):
        data = json.loads(data)
    if not isinstance(data, dict) or not isinstance(data.get("outputs"), list):
        raise ValueError("인쇄 목록에 outputs 가 없습니다")
    out = []
    for item in data["outputs"][:MAX_OUTPUTS]:
        if not isinstance(item, dict):
            continue
        kind, label = _text(item.get("kind"), 32), _text(item.get("label"), 40)
        w, h = _mm(item.get("width_mm")), _mm(item.get("height_mm"))
        if not (kind or label) or not w or not h:
            continue
        names = [n for n in (_text(x, 32) for x in item.get("names") or [] if isinstance(x, str)) if n][:8]
        out.append({"kind": kind, "label": label or kind, "paper": _text(item.get("paper"), 32),
                    "width_mm": w, "height_mm": h, "names": names})
    if not out:
        raise ValueError("인쇄 목록에 크기가 적힌 출력물이 없습니다")
    return out


def fetch(site_url, timeout=FETCH_TIMEOUT):
    """키오스크 URL 의 인쇄 목록을 읽는다. 없으면(404 · 연결 안 됨 · 형식 틀림) 예외."""
    url = manifest_url(site_url)
    if not url:
        raise ValueError("http(s) 주소가 아닙니다")
    req = urllib.request.Request(url, headers={"Accept": "application/json", "Cache-Control": "no-cache"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        raw = r.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError("인쇄 목록이 너무 큽니다")
    return parse(raw)


@dataclass
class Finding:
    """출력물 하나의 결과 — ok 면 맞는 줄이 있다, 아니면 message 가 무엇이 안 맞는지."""

    label: str
    ok: bool
    message: str


def _dims(output):
    return f"{output['width_mm']:g}×{output['height_mm']:g}mm"


def compare(outputs, rows):
    """사이트가 보낼 요청(kind + 용지 크기)마다 실제로 어느 줄로 갈지 — 인쇄 요청과 같은 규칙(routing)으로."""
    usable = [r for r in rows if r.get("printer")]
    any_paper = routing.has_any_paper(usable)
    findings = []
    for o in outputs:
        head = f"{o['label']} {_dims(o)}"
        choice = routing.choose_rows(usable, o["kind"] or o["label"], o["width_mm"], o["height_mm"])
        names = ", ".join(f"'{aliases.row_name(r)}'" for r in choice.rows)
        if not choice.rows:
            if not any_paper and usable:
                findings.append(Finding(o["label"], False,
                                        f"{head} → 용지를 정한 줄이 없어 크기로 못 고르고 첫 줄 "
                                        f"'{aliases.row_name(usable[0])}' 로 갑니다 — 줄의 [속성]에서 용지를 정하세요"))
            else:
                findings.append(Finding(o["label"], False, f"{head} → 맞는 줄 없음 — {choice.error}"))
        elif choice.warning:
            findings.append(Finding(o["label"], False, f"{head} → {names} · {choice.warning}"))
        elif choice.how == "name" and not any(routing.row_paper(r) for r in choice.rows):
            findings.append(Finding(o["label"], False,
                                    f"{head} → {names} (이름으로) — 그 줄에 용지를 정하지 않아 크기를 확인할 수 없습니다"))
        else:
            turns = " (번갈아)" if len(choice.rows) > 1 else ""
            findings.append(Finding(o["label"], True, f"{head} → {names}{turns}"))
    return findings
