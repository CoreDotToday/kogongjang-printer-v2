# -*- coding: utf-8 -*-
"""양면 카드 — 앞면과 뒷면 그림을 두 쪽짜리 그림 파일 하나로 묶는다 (2026-11-09).

사이트가 /print-image 에 back(뒷면 그림)을 함께 보내면, 받은 두 그림을 여러 쪽 TIFF 한 파일(1쪽 앞 · 2쪽 뒤)로 묶어
그 뒤로는 지금처럼 '그림 파일 하나' 로 다룬다 — 인쇄 큐 · 열쇠(job_key) · 상태 묻기는 손대지 않는다.
실제로 찍을 때 printing.print_without_margins 가 쪽마다 한 쪽씩 한 작업으로 넘긴다 (양면은 드라이버 설정대로 — 2.10.14 부터 바꾸지 않는다).

순수 로직(Pillow 만)이라 윈도우 없이도 시험할 수 있다.
"""
from PIL import Image

SUFFIX = ".tif"


def two_sided(front_path, back_path, out_path):
    """앞·뒤를 묶어 out_path 에 쓴다. 돌려주는 값: 앞면 크기 (가로, 세로) — 줄 고르기는 앞면으로 한다.

    뒷면이 앞면과 크기가 다르면 앞면 크기로 맞춘다 — 한 작업의 두 쪽은 같은 용지에 같은 크기로 찍혀야 한다.
    투명한 부분은 흰색으로 (인쇄에는 투명이 없다 — 그대로 두면 드라이버마다 검게 찍기도 한다).
    """
    with Image.open(front_path) as f, Image.open(back_path) as b:
        front = _flat(f)
        back = _flat(b)
    if back.size != front.size:
        back = back.resize(front.size, Image.LANCZOS)
    front.save(out_path, format="TIFF", save_all=True, append_images=[back], compression="tiff_lzw")
    return front.size


def pages(path):
    """그림 파일의 쪽 수 (한 장짜리 PNG·JPG 는 1)."""
    with Image.open(path) as img:
        return max(1, int(getattr(img, "n_frames", 1) or 1))


def has_alpha(img):
    """투명한 곳이 있을 수 있는 그림인가 — 알파 채널(RGBA · LA · PA) 이나 투명색(tRNS · GIF 투명 번호)이 있다."""
    return img.mode in ("RGBA", "LA", "PA") or "transparency" in img.info


def _flat(img):
    """지금 쪽(열면 첫 쪽)을 RGB 로 — 투명한 곳은 흰 바탕에 얹는다.
    2026-12-02: PA 와 RGB · L 의 투명색(tRNS)도 흰색으로 (예전엔 RGBA · LA · 투명색 있는 P 만 보았다)."""
    img.load()
    if has_alpha(img):
        rgba = img.convert("RGBA")
        out = Image.new("RGB", rgba.size, "white")
        out.paste(rgba, mask=rgba.split()[-1])
        return out
    return img.convert("RGB")
