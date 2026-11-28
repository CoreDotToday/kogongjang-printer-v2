# -*- coding: utf-8 -*-
"""이 PC 가 어느 지역(지점)의 키오스크인지 — 관리자 화면이 지역별로 나눠 보이게 (2026-11-27).

- 지점 이름(`site_name`): 설정 화면 [기본] 탭에서 사람이 적는다 (예: "동탄 1호점" — 관리자 화면이 "동탄" 지역으로 묶는다). 보여 주는 이름일 뿐이라 바꿔도 된다.
- 기기 ID(`device_id`): 처음 켤 때 한 번 만들어 설정에 남긴다. 지점 이름에 오타가 나거나 이름을 바꿔도 관리자 화면이 같은
  PC 로 알아보게 하는 열쇠다. config.json 을 통째로 다른 PC 로 옮기면 ID 도 따라가니, 새 PC 에는 설정을 옮기지 말 것.

키오스크 사이트는 이 값을 `GET /status` 로 읽어 자기 가동 신호에 싣는다.
"""
import socket
import uuid

KEY_SITE = "site_name"
KEY_DEVICE = "device_id"
MAX_NAME = 40


def clean_name(text):
    """적은 지점 이름 — 앞뒤 공백을 빼고, 줄바꿈은 한 칸으로, 40자까지."""
    return " ".join(str(text or "").split())[:MAX_NAME]


def site_name(config):
    value = config.get(KEY_SITE, "")
    return clean_name(value) if isinstance(value, str) else ""


def device_id(config):
    """이 PC 의 기기 ID. 없으면 만들어 저장한다 (저장을 못 해도 이번 실행 동안은 같은 값)."""
    value = config.get(KEY_DEVICE, "")
    if isinstance(value, str) and value:
        return value
    value = uuid.uuid4().hex[:12]
    try:
        config.set(KEY_DEVICE, value)
    except Exception:
        pass
    return value


def host_name():
    """윈도우 PC 이름. 모르면 'pc'."""
    try:
        return socket.gethostname() or "pc"
    except Exception:
        return "pc"


def describe(config):
    """`/status` 의 site 칸."""
    return {"name": site_name(config), "device_id": device_id(config), "host": host_name()}
