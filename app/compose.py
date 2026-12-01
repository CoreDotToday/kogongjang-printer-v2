# -*- coding: utf-8 -*-
"""템플릿 조판 렌더러 — PIL + qrcode. 미리보기와 인쇄가 동일 코드 경로를 사용한다."""
import base64
import io
import logging
import re
import urllib.request

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .template import (
    MIN_FONT_PT, TemplateParamError, mm_to_px, page_size_mm, resolve_asset,
)

logger = logging.getLogger(__name__)

IMAGE_FETCH_TIMEOUT = 5.0
#: 템플릿 이미지 파라미터로 http(s) 주소를 받아 이 PC 가 대신 받아 올지 — 기본 끔 (1.0.2). 켜면 예전처럼 (행사장 LAN 이미지 서버 등).
#: 끄면 아무 요청이 이 PC 를 시켜 같은 망 · 이 PC 안의 주소(공유기 관리 화면 · 127.0.0.1 의 다른 서비스)를 대신 두드리게 할 수 없다 (SSRF)
KEY_REMOTE_IMAGES = "template_remote_images"
MAX_IMAGE_BYTES = 20 * 1024 * 1024   # 이미지 파라미터(업로드·URL·data URI) 최대 크기
_URL_RE = re.compile(r"^https?://", re.I)
_DATA_URI_RE = re.compile(r"^data:image/[^;]+;base64,", re.I)


def _read_limited(resp, limit):
    """limit+1 바이트까지만 읽어 상한 초과를 감지 (거대 응답으로 메모리가 차는 것을 방지)."""
    data = resp.read(limit + 1)
    if len(data) > limit:
        raise TemplateParamError(f"이미지가 너무 큽니다 (최대 {limit // (1024 * 1024)}MB)")
    return data


def remote_images_allowed():
    """설정 template_remote_images 가 true 일 때만 http(s) 이미지 주소를 받아 온다."""
    from .config import get_config   # 조판 시험이 설정 파일 없이도 돌게 — 부를 때 읽는다

    try:
        return get_config().get(KEY_REMOTE_IMAGES, False) is True
    except Exception:
        return False


def _load_image_param(value, param):
    """bytes(업로드) | data:image;base64 URI | (설정 template_remote_images 가 켜졌을 때만) http(s) URL → RGBA 이미지.

    휴대폰 사진은 회전 정보가 EXIF에만 있으므로 exif_transpose로 실제 방향을 맞춘다.
    http(s) 주소는 기본으로 거절한다 (1.0.2 — 이 PC 가 대신 받아 오는 SSRF). 켜면 사설 IP 도 막지 않는다 — 행사장 LAN 의 이미지 서버.
    """
    if isinstance(value, bytes):
        data = value
    elif isinstance(value, str) and _DATA_URI_RE.match(value):
        try:
            data = base64.b64decode(value.split(",", 1)[1])
        except Exception:
            raise TemplateParamError(f"base64 디코드 실패: {param}")
    elif isinstance(value, str) and _URL_RE.match(value):
        if not remote_images_allowed():
            raise TemplateParamError(
                f"이미지 주소(http · https)는 받지 않습니다 ({param}) — 파일로 올리거나 data:image URI 로 보내세요 "
                f"(이 PC 가 바깥 주소를 대신 받아 오게 하려면 설정 {KEY_REMOTE_IMAGES}: true)")
        try:
            with urllib.request.urlopen(value, timeout=IMAGE_FETCH_TIMEOUT) as resp:
                data = _read_limited(resp, MAX_IMAGE_BYTES)
        except TemplateParamError:
            raise
        except Exception as e:
            raise TemplateParamError(f"이미지 URL 다운로드 실패 ({param}): {e}")
    else:
        raise TemplateParamError(f"이미지 파라미터는 파일 업로드 또는 data URI여야 합니다: {param}")
    if len(data) > MAX_IMAGE_BYTES:
        raise TemplateParamError(f"이미지가 너무 큽니다 ({param}, 최대 {MAX_IMAGE_BYTES // (1024 * 1024)}MB)")
    try:
        img = Image.open(io.BytesIO(data))
        img = ImageOps.exif_transpose(img)
        return img.convert("RGBA")
    except Exception:
        raise TemplateParamError(f"유효한 이미지가 아닙니다: {param}")


def _box_px(el, dpi):
    x, y, w, h = el["box_mm"]
    return (mm_to_px(x, dpi), mm_to_px(y, dpi), mm_to_px(w, dpi), mm_to_px(h, dpi))


def _draw_image_element(canvas, el, value, dpi):
    img = _load_image_param(value, el["param"])
    x, y, w, h = _box_px(el, dpi)

    if el["fit"] == "cover":
        scale = max(w / img.width, h / img.height)
        resized = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))))
        left = (resized.width - w) // 2
        top = (resized.height - h) // 2
        fitted = resized.crop((left, top, left + w, top + h))
        canvas.paste(fitted, (x, y), fitted)
    else:  # contain — 박스 안에 비율 유지로 중앙 배치
        scale = min(w / img.width, h / img.height)
        resized = img.resize((max(1, round(img.width * scale)), max(1, round(img.height * scale))))
        ox = x + (w - resized.width) // 2
        oy = y + (h - resized.height) // 2
        canvas.paste(resized, (ox, oy), resized)

    if el["border"]:
        bw = max(1, mm_to_px(el["border"]["width_mm"], dpi))
        draw = ImageDraw.Draw(canvas)
        for i in range(bw):
            draw.rectangle([x + i, y + i, x + w - 1 - i, y + h - 1 - i],
                           outline=el["border"]["color"])


def _load_font(font_name, size_px):
    path = resolve_asset("fonts", font_name)
    if path is None:
        raise TemplateParamError(f"폰트를 찾을 수 없습니다: {font_name}")
    return ImageFont.truetype(path, size_px)


def _wrap_lines(draw, text, font, max_width):
    """단어 단위 줄바꿈 (한국어는 공백 기준 + 초과 시 글자 단위 분할)."""
    lines = []
    for raw_line in text.splitlines() or [""]:
        current = ""
        for chunk in raw_line.split(" "):
            candidate = f"{current} {chunk}".strip()
            if draw.textlength(candidate, font=font) <= max_width or not current:
                current = candidate
            else:
                lines.append(current)
                current = chunk
        # 공백 없는 긴 문자열은 글자 단위로 자름
        while current and draw.textlength(current, font=font) > max_width:
            cut = len(current)
            while cut > 1 and draw.textlength(current[:cut], font=font) > max_width:
                cut -= 1
            lines.append(current[:cut])
            current = current[cut:]
        if current or not raw_line:
            lines.append(current)
    return lines


def _draw_text_element(canvas, el, text, dpi):
    x, y, w, h = _box_px(el, dpi)
    draw = ImageDraw.Draw(canvas)

    size_pt = el["size_pt"]
    while True:
        size_px = max(1, round(size_pt * dpi / 72))
        font = _load_font(el["font"], size_px)
        lines = _wrap_lines(draw, text, font, w)
        ascent, descent = font.getmetrics()
        line_height = ascent + descent
        total_height = line_height * len(lines)
        if total_height <= h or size_pt <= MIN_FONT_PT:
            break
        # 박스를 넘으면 1pt씩 축소하되 MIN_FONT_PT 아래로는 내려가지 않는다 (24.5 → … → 8.5 → 8)
        size_pt = max(MIN_FONT_PT, size_pt - 1)

    if el["valign"] == "top":
        ty = y
    elif el["valign"] == "bottom":
        ty = y + h - total_height
    else:
        ty = y + (h - total_height) // 2

    for line in lines:
        line_width = draw.textlength(line, font=font)
        if el["align"] == "left":
            tx = x
        elif el["align"] == "right":
            tx = x + w - line_width
        else:
            tx = x + (w - line_width) / 2
        draw.text((tx, ty), line, font=font, fill=el["color"])
        ty += line_height


def _draw_qr_element(canvas, el, data, dpi):
    import qrcode   # 쓸 때만 (1.0.4) — 키오스크는 템플릿 QR 을 쓰지 않는다. 켤 때 불러오지 않아 그만큼 빠르고 가볍다
    x, y, w, h = _box_px(el, dpi)
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_M, border=0)
    qr.add_data(data)
    qr.make(fit=True)
    matrix = qr.get_matrix()
    n = len(matrix)
    side = min(w, h)
    module = side / n
    ox = x + (w - side) // 2
    oy = y + (h - side) // 2
    draw = ImageDraw.Draw(canvas)
    for row in range(n):
        for col in range(n):
            if matrix[row][col]:
                draw.rectangle([
                    round(ox + col * module), round(oy + row * module),
                    round(ox + (col + 1) * module) - 1, round(oy + (row + 1) * module) - 1,
                ], fill=el["color"])


def render(template, params):
    """정규화된 템플릿 + 파라미터 → RGB PIL.Image. 파라미터 문제는 TemplateParamError."""
    dpi = template["dpi"]
    w_mm, h_mm = page_size_mm(template)
    canvas = Image.new("RGB", (mm_to_px(w_mm, dpi), mm_to_px(h_mm, dpi)), "white")

    if template["background"]:
        bg_path = resolve_asset("backgrounds", template["background"])
        if bg_path is None:
            raise TemplateParamError(f"배경 파일을 찾을 수 없습니다: {template['background']}")
        with Image.open(bg_path) as bg:
            canvas.paste(bg.convert("RGB").resize(canvas.size))

    for el in template["elements"]:
        value = params.get(el["param"])
        if isinstance(value, str):
            value = value.strip() or None
        if value is None:
            if el["required"]:
                raise TemplateParamError(f"필수 파라미터가 없습니다: {el['param']}")
            continue
        if el["type"] == "text":
            _draw_text_element(canvas, el, str(value), dpi)
        elif el["type"] == "image":
            _draw_image_element(canvas, el, value, dpi)
        elif el["type"] == "qr":
            _draw_qr_element(canvas, el, str(value), dpi)

    return canvas
