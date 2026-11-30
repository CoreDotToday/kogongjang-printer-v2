# -*- coding: utf-8 -*-
"""앱 전역 상수. 외부 의존성 없이 어디서든 import 가능해야 한다."""

VERSION = "1.0.1"   # 1.0.1: 키오스크 크롬 카메라 자동 허용 (2026-11-30) · 코끼리공장 전용판은 1.0.0 부터 따로 센다 (코어닷프린터 2.10.15 에서 갈라짐, 2026-11-27)
APP_NAME = "코어닷투데이 프린터 API 서버"
APP_COPYRIGHT = "© 2026 CoreDot Today"
HELP_URL = "https://github.com/CoreDotToday/coredot-printer-v2/blob/main/help.md"

DEFAULT_PORT = 8000
PORT_MIN = 1024
PORT_MAX = 65535
