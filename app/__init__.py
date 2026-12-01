# -*- coding: utf-8 -*-
"""앱 전역 상수. 외부 의존성 없이 어디서든 import 가능해야 한다."""
import sys

VERSION = "1.0.7"   # 1.0.7: 업데이트 뒤 새 판이 응답하지 않으면 옛 판으로 되돌림 · 나눠 내보내기(첫 24시간 10%) · PDF 동시 처리로 꺼지던 것 · 움직이는 그림 여러 장 인쇄 · 프록시 PC 에서 중복 실행 (2026-12-02) · 1.0.6: 업데이트로 다시 켜진 뒤 [재시작]이 키오스크 크롬을 다시 열지 않던 것 (2026-12-01) · 1.0.5: 윈도우에서 창 크기 조절 렉 — Tk 창 클래스의 전부 다시 칠하기 끔 · 끄는 중엔 탭 카드를 풀지 않음 (2026-12-01) · 1.0.4: 켤 때 바로 새 판 확인 · 받아 바꿈, 인터넷 · 인쇄 상태 따로 표시, 창 크기 조절 렉, 저사양 PC 용으로 가볍게 (2026-12-01) · 1.0.3: USB 프린터를 바꿔 꽂아도 같은 기종이면 자동으로 찾아 인쇄, USB 용지 감지 읽기 경로 고침 · [USB 진단] 줄, 카메라 자동 허용 크롬 정책 버튼, 창 크기 조절 렉 (2026-11-30) · 1.0.2: 낮에 저절로 바꾸지 않음 — 1시간마다 받아 두고 켤 때 · [지금 바꾸기] 로 교체, 외부 접속 기본 끔, 인쇄 거절도 실패로 셈 (2026-11-30) · 1.0.1: 키오스크 크롬 카메라 자동 허용 · 교체 스크립트 멈춤 고침 · 코끼리공장 전용판은 1.0.0 부터 따로 센다 (코어닷프린터 2.10.15 에서 갈라짐, 2026-11-27)
APP_NAME = "코끼리공장 프린터"            # 창 제목 · 알림 창 · 시작 화면 (1.0.2 — 예전 이름 '코어닷투데이 프린터 API 서버')
APP_NAME_EN = "Kogongjang Printer"         # 영문 이름 — exe 속성 · 시험 인쇄 바닥글
APP_COPYRIGHT = "© 2026 코끼리공장"
HELP_URL = "https://github.com/CoreDotToday/kogongjang-printer-v2#readme"

#: /health · /status 의 app — 두 번째 실행 알아보기에 쓴다. 키오스크 사이트는 이 칸을 보지 않는다
APP_ID = "kogongjang-printer"
#: 예전 이름 (1.0.1 까지 · 원래 코어닷프린터) — 이 이름으로 답하는 서버도 '이미 켜진 프린터 앱' 으로 본다
LEGACY_APP_IDS = ("coredot-printer",)
#: %LOCALAPPDATA% 아래 이 프로그램의 폴더 — 설정 · 인쇄 기록 · 로그 · 풀어 둔 프로그램 파일 (1.0.2 부터)
APP_DIR_NAME = "KogongjangPrinter"
#: 1.0.1 까지 쓰던 폴더 — 원래 코어닷프린터도 같은 폴더를 쓴다. 처음 한 번 설정을 복사해 오고 지우지 않는다 (app/migrate.py)
LEGACY_APP_DIR_NAME = "CoreDotPrinter"

DEFAULT_PORT = 8000
PORT_MIN = 1024
PORT_MAX = 65535


def frozen():
    """exe(Nuitka onefile)로 도는가 — 소스 실행 · 시험이면 False. 업데이트 · 옛 판 정리 · 로그 옮기기가 본다.
    Nuitka 는 컴파일한 모듈마다 __compiled__ 를 넣으므로 이 모듈의 globals() 로 본다."""
    return bool(getattr(sys, "frozen", False) or "__compiled__" in globals())
