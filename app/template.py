# -*- coding: utf-8 -*-
"""템플릿 로드·검증·파라미터 스키마 (PIL 비의존 — 비Windows에서도 테스트 가능).

템플릿 JSON 스키마는 docs/superpowers/specs/2026-07-19-template-printing-design.md 참고.
"""
import json
import logging
import os
import re
import shutil
import sys

from . import safefile

logger = logging.getLogger(__name__)

PAPER_SIZES_MM = {"A4": (210.0, 297.0)}
ELEMENT_TYPES = ("text", "image", "qr")
ALIGNS = ("left", "center", "right")
VALIGNS = ("top", "middle", "bottom")
MIN_FONT_PT = 8
DEFAULT_DPI = 300
_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


class TemplateError(ValueError):
    """템플릿 정의가 잘못됨"""


class TemplateNotFound(TemplateError):
    """해당 이름의 템플릿 없음"""


class TemplateParamError(ValueError):
    """요청 파라미터가 잘못됨 (API에서 400으로 변환)"""


def data_dir():
    """사용자 자원 폴더 (exe 옆 data/)"""
    return os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "data")


def bundled_dir():
    """번들 자원 폴더 (소스: src/assets, Nuitka onefile: 추출 루트/assets)"""
    return os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "assets")


def _search_dirs(kind):
    return [os.path.join(data_dir(), kind), os.path.join(bundled_dir(), kind)]


def _is_safe_name(name):
    """경로 조작 방지 — 순수 파일명(확장자 유무 무관)만 허용."""
    return bool(name) and os.path.basename(name) == name and ":" not in name and name not in (".", "..")


def resolve_asset(kind, filename):
    """data/<kind>/ 우선, 번들 assets/<kind>/ 폴백. 없으면 None."""
    if not _is_safe_name(filename):
        return None
    for base in _search_dirs(kind):
        path = os.path.join(base, filename)
        if os.path.exists(path):
            return path
    return None


def ensure_default_data():
    """data/ 폴더 생성 + 번들 기본 자원을 최초 1회 복사 (있는 파일은 덮어쓰지 않음)."""
    for kind in ("templates", "backgrounds", "fonts"):
        target = os.path.join(data_dir(), kind)
        try:
            os.makedirs(target, exist_ok=True)
        except OSError as e:
            logger.warning("data 폴더 생성 실패 (%s): %s", target, e)
            continue
        src = os.path.join(bundled_dir(), kind)
        if not os.path.isdir(src):
            continue
        for name in os.listdir(src):
            dst = os.path.join(target, name)
            if os.path.exists(dst):
                continue
            try:
                shutil.copy2(os.path.join(src, name), dst)
            except OSError as e:
                logger.warning("기본 자원 복사 실패 (%s): %s", name, e)


def _require(cond, message):
    if not cond:
        raise TemplateError(message)


def _validate_box(box):
    _require(isinstance(box, (list, tuple)) and len(box) == 4, f"box_mm은 [x,y,w,h] 4개 숫자여야 합니다: {box!r}")
    for v in box:
        _require(isinstance(v, (int, float)), f"box_mm 값은 숫자여야 합니다: {box!r}")
    _require(box[2] > 0 and box[3] > 0, f"box_mm의 폭/높이는 양수여야 합니다: {box!r}")
    return [float(v) for v in box]


def _validate_color(value, default="#000000"):
    if value is None:
        return default
    _require(isinstance(value, str) and _COLOR_RE.match(value), f"색상은 #RRGGBB 형식이어야 합니다: {value!r}")
    return value


def validate_template(data):
    """템플릿 dict 검증 + 기본값 채운 정규화 사본 반환. 실패 시 TemplateError."""
    _require(isinstance(data, dict), "템플릿 최상위는 객체여야 합니다")
    t = dict(data)

    size = t.get("size", "A4")
    if isinstance(size, str):
        _require(size in PAPER_SIZES_MM, f"지원하지 않는 용지: {size}")
    else:
        size = _validate_box([0, 0] + list(size if isinstance(size, (list, tuple)) else []))[2:]
    t["size"] = size

    orientation = t.get("orientation", "portrait")
    _require(orientation in ("portrait", "landscape"), f"orientation은 portrait/landscape: {orientation!r}")
    t["orientation"] = orientation

    dpi = t.get("dpi", DEFAULT_DPI)
    if isinstance(dpi, float) and dpi.is_integer():
        dpi = int(dpi)   # JSON에 300.0으로 저장된 경우 허용
    _require(isinstance(dpi, int) and not isinstance(dpi, bool) and 72 <= dpi <= 1200,
             f"dpi는 72~1200 정수여야 합니다: {dpi!r}")
    t["dpi"] = dpi

    background = t.get("background")
    _require(background is None or isinstance(background, str), "background는 파일명 문자열이어야 합니다")
    t["background"] = background

    _require(isinstance(t.get("name"), str) and t["name"].strip(), "name 필드가 필요합니다")

    elements = t.get("elements")
    _require(isinstance(elements, list) and elements, "elements는 비어있지 않은 배열이어야 합니다")
    seen_params = set()
    normalized = []
    for el in elements:
        _require(isinstance(el, dict), "요소는 객체여야 합니다")
        el = dict(el)
        el_type = el.get("type")
        _require(el_type in ELEMENT_TYPES, f"지원하지 않는 요소 type: {el_type!r}")
        param = el.get("param")
        _require(isinstance(param, str) and param.strip(), f"요소에 param이 필요합니다: {el!r}")
        _require(param not in seen_params, f"param 중복: {param}")
        seen_params.add(param)
        el["box_mm"] = _validate_box(el.get("box_mm"))
        el["required"] = bool(el.get("required", True))

        if el_type == "text":
            _require(isinstance(el.get("font"), str) and el["font"], "text 요소에 font가 필요합니다")
            size_pt = el.get("size_pt")
            _require(isinstance(size_pt, (int, float)) and size_pt >= MIN_FONT_PT,
                     f"size_pt는 {MIN_FONT_PT} 이상이어야 합니다: {size_pt!r}")
            el["size_pt"] = float(size_pt)
            el["color"] = _validate_color(el.get("color"))
            el["align"] = el.get("align", "center")
            _require(el["align"] in ALIGNS, f"align은 {ALIGNS}: {el['align']!r}")
            el["valign"] = el.get("valign", "middle")
            _require(el["valign"] in VALIGNS, f"valign은 {VALIGNS}: {el['valign']!r}")
        elif el_type == "image":
            el["fit"] = el.get("fit", "cover")
            _require(el["fit"] in ("cover", "contain"), f"fit은 cover/contain: {el['fit']!r}")
            border = el.get("border")
            if border is not None:
                _require(isinstance(border, dict), "border는 객체여야 합니다")
                width_mm = border.get("width_mm")
                _require(isinstance(width_mm, (int, float)) and width_mm > 0,
                         f"border.width_mm은 양수여야 합니다: {width_mm!r}")
                border = {"width_mm": float(width_mm), "color": _validate_color(border.get("color"))}
            el["border"] = border
        elif el_type == "qr":
            el["color"] = _validate_color(el.get("color"))

        normalized.append(el)
    t["elements"] = normalized
    return t


def page_size_mm(template):
    """(가로, 세로) mm — orientation 반영."""
    size = template["size"]
    w, h = PAPER_SIZES_MM[size] if isinstance(size, str) else (size[0], size[1])
    if template["orientation"] == "landscape":
        w, h = max(w, h), min(w, h)
    else:
        w, h = min(w, h), max(w, h)
    return (float(w), float(h))


def mm_to_px(mm, dpi):
    return int(round(mm * dpi / 25.4))


def load_template(name):
    """이름으로 템플릿 로드 (data/ 우선). 없으면 TemplateNotFound, 잘못되면 TemplateError."""
    path = resolve_asset("templates", f"{name}.json")
    if path is None:
        raise TemplateNotFound(f"템플릿을 찾을 수 없습니다: {name}")
    try:
        with open(path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except Exception as e:
        raise TemplateError(f"템플릿 파일을 읽을 수 없습니다 ({name}): {e}")
    normalized = validate_template(data)
    normalized["id"] = name   # 저장 대상 파일명 스템 (name 필드와 다를 수 있음)
    return normalized


def list_templates():
    """사용 가능한 모든 템플릿(정규화됨) — data/ 우선, 같은 파일명은 중복 제거. 잘못된 파일은 건너뜀."""
    templates = []
    seen_files = set()
    for base in _search_dirs("templates"):
        if not os.path.isdir(base):
            continue
        for filename in sorted(os.listdir(base)):
            if not filename.endswith(".json") or filename in seen_files:
                continue
            seen_files.add(filename)
            stem = filename[:-5]
            try:
                templates.append(load_template(stem))
            except TemplateError as e:
                logger.warning("템플릿 무시 (%s): %s", filename, e)
    return templates


def param_schema(template):
    """[{param, type, required}] — /templates 응답용."""
    return [{"param": el["param"], "type": el["type"], "required": el["required"]}
            for el in template["elements"]]


def list_assets(kind):
    """data/<kind> + 번들 <kind>의 파일명 합집합 (숨김 파일 제외, 정렬)."""
    names = set()
    for base in _search_dirs(kind):
        if os.path.isdir(base):
            names.update(n for n in os.listdir(base) if not n.startswith("."))
    return sorted(names)


def save_template(template_id, data):
    """검증 후 data/templates/<id>.json에 원자적 저장. 정규화된 dict(id 포함) 반환."""
    if not _is_safe_name(template_id):
        raise TemplateError(f"잘못된 템플릿 이름입니다: {template_id!r}")
    payload = {k: v for k, v in data.items() if k != "id"}
    normalized = validate_template(payload)

    target_dir = os.path.join(data_dir(), "templates")
    os.makedirs(target_dir, exist_ok=True)
    to_write = {k: v for k, v in normalized.items() if k != "id"}
    fd, tmp_path = safefile.new_temp(target_dir, "template.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(to_write, f, ensure_ascii=False, indent=2)
        os.replace(tmp_path, os.path.join(target_dir, f"{template_id}.json"))
    except OSError:
        try:
            os.remove(tmp_path)
        except OSError:
            pass
        raise
    normalized["id"] = template_id
    return normalized
