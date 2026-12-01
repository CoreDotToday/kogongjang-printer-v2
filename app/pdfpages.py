# -*- coding: utf-8 -*-
"""PDF 를 그림 파일로 (2026-11-10).

사이트가 /print-image 에 PDF 를 보내면 쪽마다 300dpi 그림으로 그려 그림 파일 하나로 바꾼다. 그 뒤로는 지금처럼
'그림 파일 하나' 로 다룬다 — 한 쪽이면 PNG, 두 쪽이면 앞 · 뒤 양면 카드와 같은 두 쪽짜리 TIFF (app/duplex.py).
양면 카드를 back 대신 1쪽 앞 · 2쪽 뒤의 PDF 한 파일로 보낼 수 있게 하려는 것이다.

인쇄는 지금처럼 그림을 용지에 꽉 늘려 찍는다 (printing.print_without_margins) — PDF 쪽 크기가 아니라 드라이버 용지가
크기를 정한다. 쪽 비율이 용지와 다르면 찌그러진다 (그림으로 보낼 때와 같다).

pypdfium2(크롬의 PDF 엔진)로 그린다. 순수 로직이라 윈도우 없이도 시험할 수 있다.

pdfium 은 한 번에 한 스레드만 (PDFIUM_LOCK, 2026-12-02). /print-image 는 동기 엔드포인트라 요청마다 스레드 풀에서 따로 돌아
PDF 두 장이 겹쳐 오면 to_image 가 동시에 불린다. pdfium 은 스레드에 안전하지 않아(pypdfium2 문서도 같은 말) 겹치면
파이썬 예외가 아니라 C 수준에서 프로세스째 죽을 수 있다 — 인쇄 서버 · 키오스크가 함께 꺼진다. 그래서 문서 열기부터 닫기까지
pdfium 을 부르는 곳은 모두 이 잠금 하나 안에서 한다. 이 저장소에서 pypdfium2 를 새로 쓰는 곳도 반드시 이 잠금을 써야 한다.
"""
import threading

from PIL import Image

from . import duplex

#: pdfium 을 부르는 모든 곳이 함께 쓰는 잠금 — 다른 모듈에서 pypdfium2 를 쓰면 `with pdfpages.PDFIUM_LOCK:` 안에서
PDFIUM_LOCK = threading.Lock()

DPI = 300
# 한 작업에 찍는 쪽 수 — 카드 앞 · 뒤. 그보다 많으면 받지 않는다 (나머지 쪽이 다음 카드들에 찍혀 버려진다)
MAX_PAGES = 2
# 한 변의 상한(px) — A3 긴 변을 300dpi 로 그린 크기. 큰 쪽(포스터 등)은 이 안으로 줄여 그린다 (메모리)
MAX_SIDE = 4961

PNG_SUFFIX = ".png"


class NotPrintable(ValueError):
    """PDF 를 열 수 없거나 쪽 수가 맞지 않는다 — 사이트에 400 으로 돌려준다."""


def is_pdf(path):
    """파일 머리로 PDF 인지 본다 (이름이 아니라 내용으로). PDF 규격은 머리말이 앞 1024 바이트 안에 있으면 된다."""
    with open(path, "rb") as f:
        head = f.read(1024)
    return b"%PDF-" in head


def to_image(pdf_path, out_base):
    """PDF 를 그림 파일로 그린다. 돌려주는 값: (쓴 파일 경로, 쪽 수, 첫 쪽 크기 (가로, 세로)).

    out_base 에 확장자를 붙여 쓴다 — 한 쪽이면 .png, 두 쪽이면 .tif (두 쪽짜리는 앞 · 뒤 양면 카드와 같은 꼴).
    두 번째 쪽이 첫 쪽과 크기가 다르면 첫 쪽 크기로 맞춘다 — 한 작업의 두 쪽은 같은 용지에 찍힌다.
    """
    try:
        import pypdfium2 as pdfium
    except Exception as e:
        # 빌드에서 PDF 엔진(pdfium.dll)이 빠졌다 — 500 이면 사이트가 다시 보내기만 하므로 400 으로 알린다 (사이트는 그림으로 다시)
        raise NotPrintable(f"이 판은 PDF 를 그릴 수 없습니다 — 그림(PNG·JPG)으로 보내세요 ({e})") from e

    # 열기 · 그리기 · 닫기를 한 잠금 안에서 (PDFIUM_LOCK — 동시에 부르면 프로세스째 죽을 수 있다). 그린 뒤의 PIL 저장은 밖에서
    with PDFIUM_LOCK:
        try:
            doc = pdfium.PdfDocument(pdf_path)
        except Exception as e:
            raise NotPrintable(f"PDF 를 열 수 없습니다: {e}") from e
        try:
            count = len(doc)
            if count < 1:
                raise NotPrintable("PDF 에 쪽이 없습니다.")
            if count > MAX_PAGES:
                raise NotPrintable(f"PDF 는 {MAX_PAGES}쪽까지 받습니다 (앞 · 뒤) — 이 파일은 {count}쪽입니다.")
            images = [_render(doc, i) for i in range(count)]
        finally:
            doc.close()

    first = images[0]
    rest = [img if img.size == first.size else img.resize(first.size, Image.LANCZOS) for img in images[1:]]
    if rest:
        out = out_base + duplex.SUFFIX
        first.save(out, format="TIFF", save_all=True, append_images=rest, compression="tiff_lzw")
    else:
        out = out_base + PNG_SUFFIX
        first.save(out, format="PNG")
    return out, count, first.size


def _render(doc, index):
    """한 쪽을 그린다. 부른 쪽이 PDFIUM_LOCK 을 쥐고 있어야 한다 (to_image)."""
    page = doc[index]
    try:
        width, height = page.get_size()   # 포인트 (1/72 인치)
        scale = DPI / 72
        longest = max(width, height) * scale
        if longest > MAX_SIDE:
            scale *= MAX_SIDE / longest
        bitmap = page.render(scale=scale)
        try:
            # 투명한 곳은 흰색으로 — 인쇄에는 투명이 없다 (pdfium 은 기본으로 흰 바탕에 그린다)
            return bitmap.to_pil().convert("RGB")
        finally:
            bitmap.close()
    finally:
        page.close()
