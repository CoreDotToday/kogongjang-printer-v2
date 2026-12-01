# 코끼리공장 프린터 (Kogongjang Printer) — 소스

Windows PC의 로컬 프린터를 HTTP API로 노출하는 데스크톱 앱의 소스 저장소입니다 — 아이마음 · 장난감 키오스크 사이트가
같은 PC 의 `http://localhost:8000` 으로 인쇄를 보낸다. customtkinter GUI 런처와 FastAPI 서버를 Nuitka로 단일
`KogongjangPrinter-<판>.exe`에 묶어 배포합니다. 코어닷프린터 2.10.15 에서 갈라진 코끼리공장 전용판입니다 (판 번호는 1.0.0 부터).

- **플랫폼:** Windows 10/11 전용 (`win32print`, `winreg` 사용 — Linux/WSL에서는 실행 불가, 순수 로직 테스트만 가능)
- **언어:** 한국어 (UI·문서·파일명·주석)
- **배포:** [이 저장소의 Releases](https://github.com/CoreDotToday/kogongjang-printer-v2/releases)에 `KogongjangPrinter-<판>.exe`
  (대상 PC에 Python 불필요). `v<판>` 태그를 올리면 CI 가 릴리스를 만든다 (아래 [9. 릴리스 절차](#9-릴리스-절차))
- **현재 버전:** `app/__init__.py`의 `VERSION` (릴리스 노트는 `app/changelog.py`)
- **도움말:** 앱 화면 아래 [도움말] 은 이 README 로 온다 (`app/__init__.py` `HELP_URL`)

> 아래 2.x 시절 설명(중앙제어 · 보낼 줄 등)은 코어닷프린터에서 가져온 기록입니다 — 1.0.0 에서 중앙제어는 뺐습니다.

### 1.0.6 — 업데이트 뒤 [재시작]이 키오스크 크롬을 다시 열지 않던 것

- **업데이트 직후 표시는 첫 서버 시작에만** (`PrinterAPILauncher._after_update`): 자동 업데이트는 새 판을 `--after-update` 로 켜고,
  그 첫 시작에서는 떠 있는 키오스크 크롬을 그대로 둔다 (손님 화면이 처음으로 돌아가지 않게). 예전엔 시작할 때마다 `sys.argv` 를 봐서,
  업데이트 뒤 앱을 끄기 전까지 [재시작] · 주소 바꾸기가 크롬을 닫고 다시 열지 않았다 (현장 2026-12-01 — 앱을 껐다 켜면 됐다).
  이제 첫 시작에서 한 번 쓰고 지운다.

### 1.0.5 — 윈도우에서 창 크기 조절 렉

- **창 클래스의 '전부 다시 칠하기' 끄기** (`gui.no_full_redraw_on_resize`): 윈도우의 Tk 위젯은 저마다 진짜 창(HWND)이고, Tk 가 등록하는
  창 종류(`TkTopLevel` · `TkChild`)에 `CS_HREDRAW | CS_VREDRAW` 가 붙어 있어 창 높이가 1px 바뀔 때마다 위젯 창 300여 개가 모두 다시
  칠해졌다 (파이썬 시간은 1% 미만이라 1.0.4 의 맥 수정으로는 줄지 않았다). 창이 생긴 뒤 두 비트만 끈다 — 클래스 단위라 모든 Tk 창에
  적용된다. 윈도우 실측(Ryzen 7 5825U): 끌기 한 걸음 75ms → 8ms (배율 125% 도 78 → 8), 멈춘 뒤 화면은 같다.
- **끄는 중엔 탭 카드를 풀지 않기** (`gui.freeze_while_resizing` · `gui.mouse_button_down`): 단추를 누른 채 0.12초 멈추면 끄는 도중에
  카드를 다시 배치하던 것 (2초 끌기에 6번). 주 마우스 단추를 누르고 있으면 다시 보고, 놓으면 한 번 푼다 (`RESIZE_HOLD_MAX_MS` 10초 넘으면 그래도 푼다).

### 1.0.4 — 켤 때 바로 업데이트 · 인터넷/인쇄 상태 따로 · 창 렉 · 저사양 PC 용으로 가볍게

- **켤 때 업데이트** (`updater.fetch_at_boot`): 받아 둔 판이 없어도 켜자마자 새 판을 확인해 받고, 크롬을 열기 전에 바꾼다 —
  PC 를 한 번 켜면 최신 판. 인터넷을 20초(`BOOT_CHECK_FOR`)까지 기다리고, 받기가 2분(`BOOT_DOWNLOAD_FOR`)을 넘으면 지금 판으로 켠다.
- **상태 줄 알약 셋** (`gui.health_pills`): 인터넷 · 인쇄 · 기기 ID 를 따로 칠한다 — 프린터 문제로 Wi-Fi · LAN 이 빨갛게 보이지 않는다.
- **창 크기 조절** (`gui.freeze_while_resizing`): 끄는 동안 탭 카드를 붙잡고 멈춘 뒤 한 번만 배치 (맥 300걸음 8.0초 → 1.6초).
- **가볍게**: 화면 깨어남 초당 63 → 3번(`quiet_ctk_loops` · `quiet_textbox` · `next_log_poll`(조용하면 1초까지) · `configure_if_changed`),
  네트워크 WMI 는 주소가 바뀌었거나 2분마다(`network.route_probe`), 키오스크 크롬은 프로필 lockfile 로 먼저(`kiosk.profile_in_use`),
  켤 때 '이미 켜짐' 확인은 듣는 곳이 있을 때만(`printer_server._listening_host`), 서버는 프린터 목록을 기다리지 않는다(`gui._start_on_launch`).
- **설정 읽기** (`config.Config._choose`): 고정 자리에 쓸 수 없어도 거기 있는 설정은 읽고 쓰기만 exe 옆(`_saved_beside_exe` 표시) —
  풀리면 더 나중인 exe 옆 것을 되가져온다. 표시 없는 exe 옆 설정(≤2.10.9)은 고정 자리에 설정이 있으면 읽지 않는다.
- **exe 묶음**: `uvicorn[standard]` → `uvicorn` (서버는 `http="h11"` · `ws="none"` · `loop="asyncio"` 로 정함), win32com 시험 · 예제 ·
  uvicorn 웹소켓 · httptools · uvloop 는 `--nofollow-import-to`. CI `빌드한 exe 켜 보기` 가 빌드한 exe 로 서버 · `/health` · `/status` ·
  `/print-image`(없는 프린터 → 400)를 확인해야 릴리스를 만든다.

### 1.0.3 — USB 프린터 자동 찾기 · USB 용지 감지 · 카메라 자동 허용 · 창 렉

- **USB 프린터를 다른 구멍 · 다른 기기로 바꿔 꽂아도 같은 기종이면 자동으로 찾아 인쇄** (`app/livequeue.py`): Windows 는 USB 프린터
  기기(일련번호)마다 대기열과 포트를 따로 만든다 — `EPSON L8050 Series` · USB002, `EPSON L8050 Series (2 복사)` · USB006 …
  그래서 프린터를 다른 대로 바꿔 꽂으면(기기 교체 · 예비 프린터 · 매장 간 이동) 줄에 적힌 대기열은 '연결 안 됨' 이 되고 인쇄도
  거기로 갔다. 이제 인쇄 직전과 상태 확인(10초마다) 때 줄의 대기열 이름(N)을 '지금 쓸 대기열' 로 바꾼다. 위에서부터 처음 맞는 것:

  | 조건 | 쓸 대기열 |
  | --- | --- |
  | N 의 포트가 USB 가 아님 (네트워크 · WSD · PDF) 또는 꽂힘 조회 실패 | N |
  | N 의 USB 포트 중 하나라도 꽂힘 | N |
  | N 이 뽑혔거나 Windows 에 없음 — 같은 기종으로 꽂힌 대기열(다른 줄이 쓰는 것 빼고)이 딱 1개 | 그 대기열 |
  | 그런 대기열이 2개 이상 | N (연결 안 됨 — 엉뚱한 프린터에서 나오지 않게) |
  | 없음 | N (연결 안 됨) |

  '같은 기종' 은 N 이 Windows 에 있으면 드라이버 이름이 같은 것(줄에 저장한 속성 devmode 가 드라이버마다 달라서), 지워졌으면
  복사본 꼬리표(` (2 복사)` · ` (복사 1)` · ` (Copy 2)`)를 뗀 이름이 같은 것. config 는 바꾸지 않는다 — 원래 프린터를 다시 꽂으면
  저절로 N 으로 돌아간다. 줄의 별칭 · 속성(devmode) · 용지는 그대로 쓰고 Windows 에 넘기는 이름만 바뀐다. 로그 (`server.log` ·
  [자세히 보기]) — 바뀔 때만 한 줄:

  ```
  [프린터 대신] EPSON L8050 Series 이(가) 꽂혀 있지 않아 EPSON L8050 Series (2 복사) (USB006) 로 보냅니다        ← INFO, [기록] 에도 한 줄
  [프린터 대신] EPSON L8050 Series 이(가) 꽂혀 있지 않은데 같은 기종이 여러 대 꽂혀 있어 고르지 않았습니다 — 프린터 줄에서 직접 고르세요   ← WARNING
  [프린터 대신] EPSON L8050 Series 이(가) 다시 꽂혀 있어 원래대로 보냅니다
  [프린터 대신] 대신 쓰던 EPSON L8050 Series (2 복사) 도 꽂혀 있지 않아 EPSON L8050 Series 로 되돌립니다 (연결 안 됨)
  ```

  `GET /status` 의 printers 는 `printer` 가 줄 이름 그대로이고, 대신 보내는 중이면 `using` 칸에 실제 대기열(상태 · 장 · USB 포트 ·
  [USB 진단] 은 그 대기열로 본다). `/printers` 의 `default_printer` 에도 `using`. [기본] 탭의 그 줄 아래에 '→ USB006 로 대신 — 꽂혀 있지 않아 같은 기종 … 로 보냅니다' 한 줄.
- **USB 용지 감지 — 늦게 답하는 장치** (`app/usbport.py`): 1.0.2 는 상태 요청(IOCTL_USBPRINT_GET_LPT_STATUS)을
  동기 핸들로 보내 장치가 늦게 답하면 3초 시간 제한에 걸린 조회의 답을 버리고 `logger.debug` 로만 남겼다 — 늘 조금 늦는 장치면
  [USB 상태] 줄이 영영 없다. 이제 겹친 I/O(`FILE_FLAG_OVERLAPPED`)로 보내 2.5초가 지나면 `CancelIoEx` 로 거두고 핸들을 닫는다
  (조회 전체 8초). 예외 · 시간 초과는 처음 한 번 WARNING, 되풀이는 debug. kernel32 인자 형을 64비트에 맞게(DWORD 32비트 ·
  HANDLE `c_void_p`), `GetLastError` 는 `use_last_error` 사본으로, 장치 경로는 `\\?\` 로 맞춘다 (cfgmgr32 가 이미 붙여 준다).
- **`[USB 진단]` 줄** — 서버를 켠 뒤 프린터마다 한 번 [자세히 보기] · server.log 에. 용지 감지를 쓸 수 있는지 이 줄로 본다:

  ```
  [USB 진단] EPSON L8050 Series (2 복사): 포트 USB006 · USB 장치 찾음(\\?\USB#VID_04B8&PID_1331#… · EPSON L8050 Series) · 상태 0x18 (용지 있음 · 선택됨 · 오류 아님)
  [USB 진단] …: 포트 USB006 · USB 장치 찾음(…) · 상태 읽기 실패 — 열기 오류 5(액세스 거부)
  [USB 진단] …: 포트 USB006 · USB 장치 못 찾음 (꽂힌 USB 인쇄 장치 가운데 이 포트가 없음)
  [USB 진단] …: 포트 USB006 · 조회 실패 — 8초 안에 끝나지 않음
  [USB 진단] …: 포트 USB006 · 인쇄 중이라 묻지 않음 — 대기열이 비면 다시 봅니다
  ```

  기종은 같은 핸들로 IEEE 1284 DEVICE ID(IOCTL_USBPRINT_GET_1284_ID)를 물어 `MFG` · `MDL` 로 적는다. 엡손 L8050 실측(맥 pyusb):
  평소 `0x18`, 용지만 빼면 그대로, 용지 없이 인쇄를 보내면 약 13초 뒤(현장 윈도우 1.0.2 에서는 18초 뒤) `0x30`(용지 없음 + 오류) — 장이 프린터로 넘어가 윈도우
  대기열이 비면 '쉬는 중' 으로 보고 읽어 문제로 올린다. 못 읽어도 인쇄에는 영향이 없다.
- **카메라 자동 허용 — 크롬 정책** (`app/chromepolicy.py`): 윈도우 크롬은 전용 프로필 Preferences(1.0.1)만으로는 여전히 물었다.
  [고급 설정] → [카메라 자동 허용 설정 (관리자 권한)] 을 누르면 UAC 로 권한을 받아 `reg.exe` 를 숨긴 창으로 한 번 돌려
  `HKLM\SOFTWARE\Policies\Google\Chrome\VideoCaptureAllowedUrls` 의 비어 있는 번호에 키오스크 URL 의 origin
  (`https://imaum-kiosk.chldo.ai`)을 넣는다. 있던 값은 그대로, 이미 있으면 권한을 묻지 않는다. 끝나면 다시 읽어 확인하고 [기록] 에
  '카메라 자동 허용을 설정했습니다 — 키오스크 크롬을 다시 열면 적용됩니다' (거절 · 실패도 한 줄). 버튼 옆은 지금 origin 이
  정책에 있는지(설정됨 / 안 됨 — 읽기는 권한 필요 없음). 키오스크 URL 을 바꾸면 다시 누른다. Preferences 방식은 그대로 둔다.
- **창 크기 조절 렉** (`app/gui.py`): customtkinter 스크롤 막대는 그릴 때마다 `update_idletasks` 로 창 전체를 그 자리에서 다시
  배치 · 그렸다 — 크기가 바뀔 때마다 불리므로 그 호출만 막는다. CTk 창의 `<Configure>` 는 창 자신일 때만, 탭 카드 · 탭 바탕 ·
  스크롤 칸 틀의 다시 그리기와 스크롤 막대 보이기는 멈춘 뒤 120ms 에 한 번. 맥(Tk 9) 끌기 150걸음의 파이썬 콜백 시간:
  기본 탭 9.8초 → 0.6초, [고급 설정] 편 12.8초 → 1.0초, [기록] 탭 1.2초 → 0.15초.

### 1.0.2 — 이름 · 폴더가 바뀌었습니다 (코어닷프린터 → 코끼리공장 프린터)

새 PC 에는 이 프로그램만 깝니다. 1.0.2 부터 이름 · 폴더 · 등록 이름이 원래 코어닷프린터와 겹치지 않습니다.

| | 1.0.1 까지 | 1.0.2 부터 |
|---|---|---|
| 화면 · 창 제목 · 시작 화면 | 코어닷투데이 프린터 API 서버 | **코끼리공장 프린터 (Kogongjang Printer)** — 아이마음 관리자 화면 디자인 (`app/theme.py`) |
| exe · 릴리스 자산 | `CoreDotPrinter-<판>.exe` | `KogongjangPrinter-<판>.exe` (릴리스에는 옛 이름 사본도 — 아래) |
| 설정 · 인쇄 기록 · 로그 · 풀어 둔 판 | `%LOCALAPPDATA%\CoreDotPrinter` | `%LOCALAPPDATA%\KogongjangPrinter` |
| Windows 자동 실행 이름 | `코어닷투데이 프린터서버` | `코끼리공장 프린터` |
| 키오스크 크롬 전용 프로필 | `%LOCALAPPDATA%\CoreDotKiosk` | `%LOCALAPPDATA%\KogongjangKiosk` |
| `/health` · `/status` 의 `app` | `coredot-printer` | `kogongjang-printer` (키오스크 사이트는 이 칸을 보지 않는다) |
| 한 PC 에 하나 (뮤텍스) | `Local\CoreDotPrinter` | `Local\KogongjangPrinter` |

- **옮겨 오기 (처음 한 번, `app/migrate.py`)**: 새 폴더에 `config.json` 이 없고 옛 폴더(`CoreDotPrinter`)에 있으면 `config.json` 과
  인쇄 기록(`printed\` — 열쇠 기록 · 날짜별 장수)을 **복사**해 온다. 기기 ID · 지점 이름 · 키오스크 URL · 프린터 줄이 그대로 이어진다.
  옛 폴더는 지우지도 고치지도 않는다 (같은 PC 의 원래 코어닷프린터가 쓴다). 복사한 뒤로는 새 폴더만 쓴다 — 그래서 원래 코어닷프린터와
  설정을 같이 쓰던 문제(기기 ID 가 섞임)도 없어진다. 로그 · 풀어 둔 판은 옮기지 않는다. 로그 창에 한 줄 남긴다.
- **자동 실행**: 옛 이름 등록은 그 경로가 지금 이 exe 일 때만 새 이름으로 옮기고 지운다 (`autostart.adopt_legacy`). 다른 exe 의 등록은 그대로.
- **옛 판 폴더 정리**: `CoreDotPrinter` 안에서는 이 프로그램이 풀어 둔 판(0.0.9 · 1.0.0 · 1.0.1)만 지운다 — 2.x(원래 코어닷프린터)는 그대로.
- **키오스크 창**: 1.0.1 → 1.0.2 업데이트로 다시 켜지면 옛 프로필(`CoreDotKiosk`)의 키오스크 창을 한 번 닫고 새 프로필로 연다
  (새 프로필이라 그 크롬의 사이트 저장값 · 쿠키는 새로 시작한다. 카메라 허용은 열 때 다시 적는다).
- **두 번째 실행 알아보기**: `/health` 의 `app` 이 새 이름이든 옛 이름이든 '이미 켜짐' 으로 본다.
- **자동 업데이트 잇기**: 새 판은 자산 `KogongjangPrinter*.exe` 를 먼저, 없으면 `CoreDotPrinter*.exe` 를 고른다. 이미 깔린 0.0.9 ~ 1.0.1 은
  `CoreDotPrinter*.exe` 만 찾으므로 1.0.2 이후 릴리스에는 같은 exe 를 두 이름으로 붙인다(CI). 교체는 지금 실행 중인 exe 자리 · 이름
  그대로라, 옛 이름(`CoreDotPrinter-1.0.1.exe`)으로 깔린 PC 는 파일 이름이 그대로여도 안은 새 판이다.
- **USB 용지 상태 (`app/usbport.py` · `app/printwatch.py`)** — 1.0.3 고침은 위 [1.0.3](#103--usb-프린터-자동-찾기--usb-용지-감지--카메라-자동-허용--창-렉): USB 프린터에 직접 용지 상태를 묻는다(IEEE 1284 상태 바이트, 10초마다 · 인쇄 중이 아닐 때만) — 기종에 따라 안 될 수 있다, 로그 `[USB 상태]` 줄로 확인 (용지 없음+오류면 문제 `용지가 없습니다 (프린터가 USB 로 알림)`, 용지 없음만이면 그 프린터에서 '용지 있음'을 본 뒤에만 문제 · 아니면 `usb_hint`). 읽던 프린터를 한두 번 못 읽은 것은 넘기고 잇달아 3번(30초) 못 읽어야 '읽지 못함' — 같은 용지 없음이 되풀이 찍히지 않게. 윈도우 대기열을 못 읽은 때는 포트를 열지 않는다.
- **화면 정리 (`app/gui.py` · `app/events.py`)**: 탭은 [기본] · [기록] 둘. [템플릿] 탭은 뺐다(아이마음 · 장난감 키오스크는 템플릿을 안 쓴다 — `/templates` · `/print-template` · `/preview-template` API 는 그대로). [기록] 은 쉬운 한 줄(인쇄 받음 · 보냄 · 거절 · 중복, 프린터 문제 · 다시 정상, 인터넷, 키오스크 화면, 업데이트, 설정 저장 — 최근 200줄, 빨강 문제 · 초록 정상 복귀)이고 기술 기록은 [자세히 보기] · `server.log` 에만. [기본] 아래에 최근 3줄. 포트 · 외부 접속 · 원격 제어 · 밤 업데이트 시간 · 확대율 · 시작 옵션 · 설명 글은 [고급 설정] 안(기본 접힘, 편 상태는 설정 `gui_advanced_open`).
  창 높이는 처음 열 때 화면 작업 영역(작업 표시줄 뺀 자리)에 맞춰 870 에서 줄이고(1366×768 → 688, 1920×1080 · 125% → 785), 화면에 넉넉히
  들어가지 않으면 작업 영역 맨 위에 둔다. 최소 600 — 시작 버튼 · 하단 줄 · 최근 기록 3줄은 늘 보이고 [기본] 탭의 칸은 스크롤로 닿는다.

---

## 1. 빠른 시작

### 소스로 실행 (Windows)

```bat
python -m venv build_venv
.\build_venv\Scripts\activate
pip install -r requirements.txt
python printer_server.py
```

- **설정(`config.json`)과 인쇄 기록(`printed/`)은 `%LOCALAPPDATA%\KogongjangPrinter`** 에 둡니다 (1.0.1 까지 `CoreDotPrinter` — 위 표) — exe 를 어디에 두든, 옮기든, 새 판을
  다른 폴더에서 켜든 같은 설정을 씁니다 (2.10.10, `app/config.py` `fixed_config_path`). 처음 켤 때는 예전 판이 exe 옆에 둔
  `config.json`(없으면 자동 실행에 등록된 exe 의 폴더 · 바탕 화면 · 다운로드 가운데 가장 나중 것)을 이어받고, exe 옆의 옛
  보낼 줄도 옮겨 옵니다. 그 자리에 쓸 수 없는 PC 만 예전처럼 exe 옆. 경로를 정해 준 시험 도구(`Config(path)`)도 예전처럼.
- **로그(`startup.log` · `error.log` · `server.log`)도 `%LOCALAPPDATA%\KogongjangPrinter\logs`** (2.10.11 을 10-28 다시 낸 판 — 바탕 화면의 exe 옆에
  쌓이지 않게). 예전 판이 exe 옆에 남긴 로그는 처음 켤 때 그리로 옮깁니다(같은 이름이 있으면 `exe옆-` 을 붙여서). 거기 쓸 수
  없는 PC 만 exe 옆.
- '이 PC 를 중앙으로' 를 켜면 exe 옆에 **`중앙제어` 폴더 하나**가 생기고 `central.exe` · `central.exe.json` · `데이터`(중앙의 큐 ·
  기록)가 다 그 안에 들어갑니다 (2.10.11 을 10-28 다시 낸 판). 10-28 전 판까지 exe 옆에 바로 두던 `central.exe` · `central.exe.json` · `중앙데이터` 는
  중앙이 돌고 있지 않을 때 그 폴더로 옮깁니다 — 못 옮긴 동안은 예전 자리를 그대로 써 데이터가 둘로 갈리지 않습니다.
  자리가 바뀌므로 윈도우 방화벽 창이 한 번 더 뜹니다 (central.exe 의 [허용]).
- `data/`(틀 · 배경 · 글꼴을 직접 넣을 때)는 실행 파일 옆입니다.
- exe 가 풀어 두는 프로그램 파일은 `%LOCALAPPDATA%\KogongjangPrinter\<판>` (두 번째 실행부터 빠른 까닭) — 켜진 지 20초 뒤 옛 판의
  폴더(판마다 120~130MB)를 지웁니다. 지금 켜진 판 · 다른 프로그램이 쥔 폴더는 두고, 이름을 바꾼 뒤 지워 반쯤 지운 폴더가 남지 않게
  (`app/cleanup.py`, 개발 실행에서는 안 함).
- 프로젝트 루트에서 `python src/printer_server.py`로 실행해도 경로가 `src/` 기준으로 잡힙니다 (`_normalize_argv0`).

### 단위 테스트

```bat
.\build_venv\Scripts\python -m unittest discover -s tests -t . -v
```

pytest 없이 stdlib `unittest`만 씁니다. `app.api`·`app.printing`을 부르는 시험(보낼 줄·돌려받기·맡긴 장·비상용 줄·단독 정답 등)은
FastAPI·PIL·pywin32가 있어야 해 Windows에서 돌립니다 — WSL·Linux에서는 그 시험들이 import에서 멈추고 순수 로직 시험만 돈다
(아래 [8. 테스트](#8-테스트) 참고).

### 실행 파일 빌드 (Windows)

```bat
.\build_venv\Scripts\activate
python build_release.py
```

- 결과: `dist/KogongjangPrinter.exe` → `release/KogongjangPrinter-<판>.exe` (예: `KogongjangPrinter-1.0.2.exe`). 옛 이름 사본은 CI 가 만든다
- Nuitka `--mode=onefile`, `--enable-plugin=tk-inter`, 번들 자산 `assets/` 포함. 첫 빌드는 수 분 소요
- 콘솔 모드 `attach`: 더블클릭이면 콘솔 없음, cmd에서 실행하면 그 창에 출력이 붙음
- 압축 해제 폴더 고정 `%LOCALAPPDATA%\KogongjangPrinter\<버전>`: 한 번만 풀고 재사용 (두 번째 실행부터 즉시 기동)
- 빌드 시 PIL로 `dist/splash.png`(시작 화면 — 하늘색 바탕 흰 카드에 '코끼리공장 프린터' · 판, 맑은 고딕. 빌드 PC 에 없으면 나눔)를
  생성해 onefile 스플래시로 사용 (창 생성 시 `app.diag`가 내림)
- **`--zig`는 쓰지 않습니다.** zig 링커가 `.pdb`를 만들어 onefile 빌드가 FATAL로 실패합니다
  (공개 repo `docs/nuitka-customtkinter-guide.md`)
- 새 패키지를 추가하면 보통 `build_release.py`의 `--include-package` 목록에도 넣어야 합니다
- **저장소 경로에 한글이 있으면 빌드가 깨집니다** (`바탕 화면\…` 등). Nuitka 의 DLL 검사(Dependency Walker)가
  8.3 짧은 이름을 latin1 로 읽다 `AssertionError … mfc140u.dll` 로 멈춥니다. 정션(junction)으로는 안 됩니다 —
  파이썬이 가상환경의 실제 경로를 풀어 버립니다. 영문 폴더로 복사해서 빌드하세요 (`build_venv` 포함, `.git`·`dist`·`release` 제외):
  `robocopy "<저장소>" C:\cdbuild-src /MIR /XD .git dist release __pycache__ /XF config.json` → `cd C:\cdbuild-src` → 위 명령 →
  `C:\cdbuild-src\release\*.exe` 를 가져옵니다

---

## 2. 저장소 구조

```
printer_server.py      진입점 (~120줄): argv0 정규화, chdir, 진단 로그(startup.log) 단계 기록,
                       stderr→error.log(+콘솔), /health로 중복 실행 감지, GUI 기동
app/
  __init__.py          VERSION·APP_NAME·포트 상수 — 외부 의존성 없음 (어디서든 import 가능)
  diag.py              기동 진단 — startup.log 단계 기록, 로그 폴더 폴백, stderr Tee, onefile 스플래시 내리기
  config.py            config.json 싱글턴 (스레드 안전, 원자적 저장, 검증된 port 프로퍼티)
  jobs.py              PrintJobQueue — 단일 워커 스레드 순차 인쇄, 상태 추적, 임시 파일 정리, 대기열 상한, drain
  printing.py          [win32] 프린터 열거·연결 여부·여백 없는 인쇄 (DC 음수 오프셋)
  aliases.py           프린터 줄(별칭·프린터·속성) 정리·요청 해석·검증 — 순수 로직
  devmode.py           [win32] 프린터 드라이버 인쇄 설정(DEVMODE) 꺼내기·검증·적용·용지 조회 (ctypes). 헤더 해석은 순수 로직
  touch.py             터치 화면 보조 — 입력 칸 터치 시 Windows 터치 키보드 표시(ITipInvocation), 길게 누르기(오른쪽 클릭) 편집 메뉴
  usbport.py           USB 프린터 포트의 실제 연결 여부 (cfgmgr32 PnP 조회 — 스풀러는 뽑힌 프린터도 '정상'으로 보고함) · 상태 바이트 · [USB 진단]
  livequeue.py         줄의 USB 프린터가 뽑혀 있으면 같은 기종으로 꽂힌 대기열을 대신 쓴다 — [프린터 대신] (1.0.3, 판단은 순수 로직)
  chromepolicy.py      키오스크 크롬 카메라 자동 허용 — 크롬 정책 VideoCaptureAllowedUrls (관리자 권한, 1.0.3)
  autostart.py         [win32] HKCU Run 레지스트리 등록/해제, exe 경로 변경 시 자동 갱신
  kiosk.py             Chrome 키오스크 실행/종료 (전용 프로필 디렉토리, 남은 프로세스는 WMI 로 찾아 정리 — PowerShell 을 띄우지 않음)
  template.py          템플릿 JSON 로드·검증·저장·자산 탐색 (PIL 비의존 — WSL 테스트 가능)
  compose.py           PIL+qrcode 조판 렌더러 (텍스트 줄바꿈/축소, cover/contain 이미지, QR, EXIF 회전)
  api.py               FastAPI 엔드포인트, 사전 검증, 업로드 제한, 원격 제어 보호, GUI 선택 프린터 상태
  server.py            uvicorn 백그라운드 래퍼 (started 감지, join 기반 stop, /health 로그 필터, server.log)
  gui.py               customtkinter 런처 — [기본]/[기록] 탭, [고급 설정] 접기, 프린터 상태 백그라운드 조회
  events.py            쉬운 기록 — 현장 직원이 알아야 할 일만 쉬운 한 줄로 (메모리 200줄, 화면 [기록] 탭)
  netutil.py           내부 IP 조회 (UDP 라우팅 → 호스트명 폴백)
  routing.py           키오스크 요청 → 프린터 줄 (용지 크기 먼저, 겹치면 이름, 엇갈리면 이름 + 경고, 크기가 없으면 이름 → 그림 비율) — 중앙과 같은 시험표 kind_rules.json. 순수 로직
  once.py              같은 job_key 는 한 번만 — 두 번째는 첫 요청의 답 (메모리, 10분). 순수 로직
  infopage.py          프린터 줄의 [시험] 한 장 — 줄 이름·윈도우 프린터 이름·별칭·용지·포트·PC (lines 는 순수 로직, render 는 PIL)
  central.py           중앙제어 — 중앙 프린터앱의 인쇄 대행 (연결 번호 페어링, UDP 자동 찾기, 신호·명령 긴 폴링, 사이트 카드 전달). stdlib, win32 는 LocalPrinters 안에서만
  pin_join.py          연결 키(숫자 4자리)로 붙기 — SPAKE2, 키는 오가지 않는다. 중앙과 같은 파일. stdlib
  secret.py            config.json 의 비밀(연결 키·중앙마다의 토큰)을 윈도우 DPAPI(이 PC 범위)로 감춤 — 다른 PC 에서는 빈칸
  pdfpages.py          PDF 를 그림으로 (2026-11-10) — /print-image 의 PDF 를 쪽마다 300dpi 로 그려 한 쪽이면 PNG, 두 쪽이면 앞 · 뒤 양면 카드와 같은 두 쪽 TIFF (pypdfium2)
  outbox.py            보낼 줄 — 열쇠마다 한 기록(그림 .bin + 상태 .json): 받았는지 모를 때 들고 있다 다시 보냄, 중앙에 보낸 장·이 PC 에서 뽑은 장·돌려받기·맡긴 장
  ledger.py            중앙제어 기록 폴더 하나 — 보낼 줄 + 지시 일지 commands.json (설정 옆 → LOCALAPPDATA → 임시 폴더, 다른 후보 폴더의 기록은 모음)
  image_cache.py       중앙에 넘긴 장의 그림을 메모리에 잠시 (D1-8, 기능 image-cache) — 지시의 sha256 이 같으면 다시 받지 않고 뽑는다
  giveback.py          정리하고 끄기·돌려받기 (C-5) — [중앙제어 사용] 을 끌 때 아직 안 넘긴 이 PC 의 장을 돌려받아 이 PC 의 맞는 줄로 뽑는다
  entrusted.py         맡긴 장 되찾기 (C-6) — 중앙에 보낸 장의 그림을 '나옴' 까지 남겨, 중앙에 3분 넘게 닿지 않으면 운영자가 골라 이 PC 에서 뽑는다
  emergency.py         비상용 줄 (16-12) — 넘기기만 하는 PC 가 중앙 PC 프린터 설정 사본을 들고 있다가, 중앙이 죽어 같은 드라이버의 프린터를 옮겨 꽂으면 켠다
  central_host.py      이 PC 를 중앙으로 — central.exe 받기(크기·SHA-256 확인)·띄우기(포트 8100)·지켜보기·다시 띄우기·끄기. 중앙을 띄우는 곳은 여기뿐
  fake_printers.py     가짜 프린터 (부하 시험) — 인쇄하지 않고 한 장 20~25초·가끔 '용지 없음' 을 흉내, '가짜 프린터 1·2' 를 더 알림. 신호 mode simulate
  firewall.py          방화벽 상태 읽기만 — 이 프로그램·central.exe 가 허용인지 막힘인지 (COM HNetCfg.FwPolicy2), [방화벽 설정 열기] 는 윈도우 화면을 연다.
                       바꾸지 않는다 (2026-10-24: 관리자 PowerShell 로 규칙을 바꾸던 [방화벽 허용] · 크롬 정책을 쓰던 [크롬 허용 미리 하기] ·
                       elevate.py 를 걷음 — 다른 PC 의 디펜더가 '윈도우 설정 변경' 으로 보고 프로그램을 막았다. 허용은 윈도우 · 크롬이 띄우는 창의 [허용])
  changelog.py         릴리스 노트 데이터 (GUI 릴리스 노트 창이 읽음)
assets/                번들 자산 — templates/*.json, backgrounds/*.png, fonts/*.ttf (exe에 포함)
tests/                 unittest (가짜 중앙·가짜 프린터, 진짜 인쇄 없음) + 시험표 kind_rules.json·contract.json·golden_standalone.json
build_release.py       Nuitka 빌드 스크립트
requirements.txt       고정 버전 의존성 (런타임 + 빌드)
.github/workflows/ci.yml  GitHub Actions — Windows 테스트·빌드
```

런타임 생성물(커밋 금지, `.gitignore` 처리됨): `config.json`, `data/`, `error.log*`, `server.log*`, `중앙제어/`,
`build_venv/`, `dist/`, `release/`.

---

## 3. 동작 개요

### 기동 순서 (`printer_server.py` → `gui.PrinterAPILauncher`)

1. `sys.argv[0]` 절대 경로화 → exe 폴더로 `chdir` → `startup.log`에 "start" + 환경 정보 기록
2. 이전 `error.log`를 `error.log.1`로 보존하고 stderr를 새 `error.log`로 (콘솔이 있으면 양쪽에, 라인 버퍼링)
3. 이름 있는 뮤텍스 `Local\KogongjangPrinter` · `config.port`로 `GET /health` 프로브 → 응답의 `app` 이 `"kogongjang-printer"` 또는 옛 이름
   `"coredot-printer"` 면 "이미 켜져 있습니다" 경고 후 종료
   (남의 서비스가 포트를 쓰는 경우엔 GUI를 띄워 포트를 바꿀 수 있게 함)
3-1. **켤 때 교체** (1.0.2, `updater.apply_on_boot`) — 지난번에 받아 둔 확인된 새 판이 있으면 GUI · 키오스크 크롬을 열기 전에
   교체 스크립트를 띄우고 끝낸다 (새 판이 `--after-update` 로 켜진다). 받아 둔 게 없으면 기다리지 않고 다음 단계로
4. GUI: 설정 복원 (1.0.2 부터 `data/` 는 켤 때 풀지 않는다 — 없으면 번들 `assets/` 를 쓴다. 직접 넣을 때만 만든다) → 인쇄 워커 기동 → 프린터 목록 백그라운드 조회
5. `auto_start`가 켜져 있으면 레지스트리 경로를 현재 exe로 갱신하고 0.5초 뒤 서버 자동 시작

### 서버 시작/중지 (`gui` ↔ `server.UvicornServer`)

- 바인드 호스트: `allow_external`이 참이면 `0.0.0.0`, 아니면 `127.0.0.1` (재시작 시 적용). **1.0.2 부터 기본은 끔(127.0.0.1)** —
  같은 PC 의 키오스크 크롬(https 사이트 → `http://localhost:8000`)은 그대로 된다. 다른 출처 허용(CORS `*`)은 이것과 따로라 그대로 둔다.
  설정에 사용자가 [외부 접속 허용] 으로 켜 둔 값이 있으면 그 값을 쓴다 (`config.allow_external`)
  어느 쪽이든 IPv6 루프백 `[::1]` 도 함께 듣는다 (`app/server.py listen_hosts`) — 크롬은 localhost 를 `::1` 부터 이어, 127.0.0.1 만 들으면 윈도우에서 새 연결마다 늦었다. `::1` 을 못 묶으면(IPv6 꺼짐) 로그 한 줄 뒤 127.0.0.1 만

### 자동 업데이트 (`app/updater.py`, 1.0.2)

낮에 손님이 있을 때 저절로 바뀌지 않는다. 새 판 확인 · 받기는 뒤에서 하고, 바꾸는 때는 아래 셋뿐이다 — **켤 때 · 밤 시간대(기본 22~05시) · 앱 버튼**.

- **확인 · 받기**: 켜고 2분 뒤 한 번, 그 뒤로 **1시간마다** 공개 릴리스(`CoreDotToday/kogongjang-printer-v2`, 설정 `update_repo`)의
  latest 를 본다. 더 높은 판이면 exe 옆 `.download` 로 받고 크기 · SHA256(GitHub digest)을 확인해 `.download.json`(태그 · 지문)에 적어 둔다 (`ready`).
  앱 화면 버전 옆의 **[업데이트 확인]** 은 한 시간을 기다리지 않고 바로 확인 · 받는다 (바꾸지는 않는다).
- **① PC(프로그램)를 켤 때**: 받아 둔 판이 있으면 크롬을 열기 전에 바꾼다 — 지문을 다시 보고, 판 번호가 지금보다 높을 때만.
  받아 둔 판이 없으면 그 자리에서 확인해 받고 바꾼다 (1.0.4 — 인터넷 20초 · 받기 2분까지, 넘으면 지금 판으로 켜고 뒤에서 받는다).
  `--after-update` 로 켜진 직후에는 바꾸지 않는다. 같은 판으로 2번 바꾸려 했는데도 옛 판이면 더 하지 않는다 (화면 버튼으로는 된다).
  그래서 PC 를 한 번 켜면 최신 판이 된다 (1.0.2 · 1.0.3 은 켠 뒤 받아 두기만 해 두 번 켜야 했다).
- **② 밤 시간대** (`Updater.try_night_swap`): PC 를 끄지 않고 계속 켜 두는 매장을 위해. 아래가 모두 맞으면 바꾼다 —
  받아 둔 확인된 판이 있다 · 지금이 시간대 안이다(PC 시계, 기본 **22:00 ~ 05:00**, 자정을 넘는 시간대도 된다) · 인쇄 대기열이 비었다 ·
  마지막 인쇄(장을 받거나 끝낸 때) 뒤 **10분**이 지났다 (켠 뒤 인쇄가 없었으면 지난 것으로 본다). 받아 둔 판이 있으면 뒤 스레드가
  **5분마다** 이 조건을 본다 (새 판 확인은 그대로 1시간마다). 바꿀 때 [기록] 탭에 `밤 시간이라 새 판 v1.0.3 으로 바꿉니다` 한 줄.
  시간대는 앱 화면 **[고급 설정] → 업데이트 → 밤에 바꾸는 시간** (설정 `update_window`, 예 `"01:00-05:00"`) — **비우면 끔**(켤 때 · 버튼으로만).
  틀린 글이 설정에 적혀 있으면 끈 것으로 보고 로그에 한 번 경고한다. 켤 때와 같은 횟수(`boot_tries`, 2번)를 세어, 교체가 계속
  실패해도 밤새 몇 분마다 껐다 켜지지 않는다. 받아 둔 판의 안내 글도 이에 맞춘다
  (`새 판 v1.0.3 을 받았습니다 — 오늘 밤 22시 이후나 다음에 켤 때 바뀝니다`, 정보 카드 둘째 줄 오른쪽에 `새 판은 오늘 밤 22시 이후 바뀜`).
- **③ 앱 화면의 [지금 v1.0.x 로 바꾸기]**: 받아 둔 판이 있을 때만 보인다. 확인 창 뒤 바꾼다. 인쇄 대기열이 비어 있지 않으면 거절한다.
- 바꾸기는 1.0.1 의 교체 스크립트 그대로 (숨긴 콘솔 · 파일로 확인 · 60번 상한 뒤 강제 종료 · 못 바꾸면 .bak 되돌림).
  설정 · 기기 ID · 인쇄 기록 · 장수는 exe 와 따로 있어 그대로다.
- **새 판이 켜졌나 · 되돌리기** (2026-12-02): 새 판은 자기 서버가 `/health` 에 답하면 `%LOCALAPPDATA%\KogongjangPrinter\update-ok-<판>`
  을 남기고(서버 자동 시작이 꺼진 PC 는 창이 뜨면), 교체 스크립트는 이것을 **180초**까지 기다린다. 그때 새 판 프로그램이 아직 떠 있으면
  (부팅 직후 · 느린 PC) **600초**까지 더 기다린다. 오면 `.bak` 을 지우고, 새 판이 끝나 버렸거나 600초가 넘으면 새 판을
  끄고 `.bak` 을 되돌려 옛 판을 켜고 그 태그를 `update-bad-versions.txt`(같은 폴더)에 적는다 — 그 태그는 이 PC 에서 다시 받지 않는다.
  스크립트는 **옛 판이 만든다** — 이 보호는 이 코드가 들어간 판이 깔린 **다음** 업데이트부터 걸린다.
- **나눠 내보내기** (2026-12-02): 릴리스가 나온 지 24시간이 안 됐으면 기기 ID 로 정한 0~99 칸이 10 보다 작은 PC(약 10%)만 받는다.
  나머지는 하루 뒤 받는다 — 서버 없이 GitHub 릴리스의 `published_at` 만 본다.
- 관리자 화면(CMS)에서는 판만 본다 — `GET /status` 의 `update` 칸. CMS 에서 바꾸는 API 는 없다 (1.0.2 에서 뺐다).
- 소스(.py) 실행 · 설정 `auto_update: false` 면 꺼짐.
- 시작 판정은 200ms 간격으로 `uvicorn.Server.started`를 폴링 (최대 5초). 스레드가 죽으면(포트 충돌) 실패 팝업
- 세대 토큰(`_server_generation`)으로 중지 후 남은 폴링 체인을 무효화
- `stop()`은 `should_exit` 후 스레드 `join(3초)` — 포트 해제를 보장해 즉시 재시작 가능

### 인쇄 경로

```
POST /print-image ─┐                       jobs.submit(path, printer, filename)
POST /print-template ─ compose.render ─┐          │
GUI 테스트 인쇄 ─ compose.render ──────┴──────────┘
                                                   ▼
                       PrintJobQueue 워커 스레드 ── printing.print_without_margins(path, printer, doc_name)
                                                   └─ 성공/실패와 무관하게 임시 파일 삭제
```

- 프린터 우선순위: 요청 `printer` > GUI 첫 줄(기본 프린터) > Windows 기본
- **프린터 줄** (GUI 프린터 설정, `printer_rows`): 줄마다 연결 상태 표시등·별칭·프린터·속성을 가진다.
  첫 줄이 기본 프린터(끝에 `+`), `+`로 추가한 줄은 끝에 `−` (최대 6줄, 줄 수만큼 창 높이가 늘어남).
  제목 옆 `새로고침`은 모든 줄의 프린터 목록·연결 상태·용지 표시를 갱신한다
- 요청 `printer`에는 실제 프린터 이름 대신 **별칭**을 보낼 수 있다 — 한 PC에 종류가 다른 프린터가 여러 대일 때
  사이트는 `printer=라벨용`만 보내고 실제 프린터는 PC마다 줄에서 연결한다.
  별칭은 비워도 된다 — 그 줄은 Windows 프린터 이름으로 불린다 (같은 기종 여러 대는 Windows가 `… (복사 1)`처럼
  이름을 나눠 주므로 별칭 없이도 구분된다). **프린터가 다르면 같은 별칭을 붙여도 된다** (2.10.11 — `photo` 두 대:
  `printer=photo` · kind `photo` 로 온 장은 그 줄들을 번갈아 쓴다, `aliases.find_rows`). 같은 프린터를 두 줄 이상 쓸 때만
  별칭으로 갈라야 한다 (그 줄들은 속성 · 용지가 다르다)
- **속성** 버튼으로 줄마다 **드라이버 인쇄 설정**(용지 크기·종류·방향·품질·여백 없음 등)을 지정한다 —
  드라이버 설정 창에서 고른 결과(DEVMODE)를 통째로 저장했다가 인쇄할 때마다 함께 넘긴다.
  Windows의 '인쇄 기본 설정'은 바꾸지 않으므로 다른 프로그램의 인쇄에는 영향이 없다.
  같은 프린터로 줄을 여러 개 만들어 용지를 다르게 쓸 수 있다. 별칭으로 온 요청은 그 줄의 속성을,
  프린터 이름으로 온 요청은 그 프린터의 별칭 없는 줄(없으면 맨 위 줄)의 속성을, 프린터 미지정 요청은 첫 줄의 속성을 쓴다.
  속성이 없는 줄은 Windows 기본 설정.
  저장된 속성이 지금 드라이버와 맞지 않으면(드라이버 교체, 다른 PC에서 복사한 config.json) 경고를 남기고
  Windows 기본 설정으로 인쇄한다. 프린터에 등록하는 설정(용지 정의 등록, 장치 옵션)은 여전히 Windows의 프린터 속성에서 해야 한다.
  **줄의 속성은 이 PC 가 혼자 뽑을 때만 쓴다** — 중앙제어로 중앙이 보낸 장은 중앙 대시보드에서 고른 드라이버 설정
  (`central_driver_settings`) 그대로, 없으면 Windows 기본 설정 + 중앙의 용지 칸 (2.10.11, `central.LocalPrinters.devmode_for`)
- 줄 맨 앞 표시등이 그 프린터의 **연결 여부**를 보여 준다 (초록 연결됨 / 빨강 미연결, 마우스를 올리면 글자로도 표시).
  프린터 선택 목록에도 프린터마다 `이름 · 연결됨/미연결`이 붙는다. 프린터 목록 조회(30초 주기·새로고침) 때 함께 갱신되고,
  바뀌면 서버 로그에 `프린터 연결 상태 변경: …`을 남긴다.
  연결 여부만 본다 — 용지 없음·잉크 부족 같은 세부 상태는 드라이버가 Windows에 올려줄 때만 알 수 있어 믿을 수 없다
  (USB 프린터는 `usbport`의 PnP 조회로 판단, 가상·네트워크 프린터는 판단할 수 없어 연결된 것으로 표시)
- 사전 검증(프린터 존재, 이미지 유효성, 크기)에 실패하면 큐에 넣기 전 4xx
- 여백 없는 인쇄: 물리 여백만큼 음수 오프셋으로 그려 용지 전체에 **늘려서** 출력. 종횡비 보정은 의도적으로 하지 않음 (설계 합의)

### 템플릿 조판

- 템플릿 = `data/templates/<id>.json` (없으면 번들 `assets/templates/`). `id`는 파일명 스템, `name`은 표시용
- 요소 타입: `text`(폰트·pt·정렬·자동 줄바꿈·박스 초과 시 1pt씩 축소, 최소 8pt), `image`(cover/contain·테두리), `qr`
- 좌표는 mm. 렌더 시 `dpi`로 px 변환. 미리보기와 인쇄가 같은 `compose.render` 경로
- 폰트·배경은 `data/<kind>/` 우선, 번들 `assets/<kind>/` 폴백. 파일명은 경로 요소 없는 순수 이름만 허용
- 1.0.2 부터 화면의 [템플릿] 편집 탭은 없다 — 템플릿은 `data/templates/<id>.json` 을 직접 고치면 API 에 바로 반영된다
- 스키마 상세: 공개 repo `docs/superpowers/specs/2026-07-19-template-printing-design.md`

### 중앙제어 (`app/central.py`, v2.10)

행사장에 키오스크 PC 가 여러 대이고 프린터가 그 PC 들에 흩어져 있을 때, **중앙 PC 한 곳(card_print 중앙 프린터앱)에서
모든 프린터를 보고 카드를 배분**하는 구성. 켜면 이 프로그램이 그 중앙의 **인쇄 대행**이 된다 — 키오스크 PC 에 따로
켤 것이 없다.

```
키오스크 사이트 ── POST /print-image ──▶ 이 프로그램 ── 중앙 큐로 전달 (kind·name·ref·host) ──▶ 중앙 PC (큐·대시보드)
                                            ▲                                                   │
                                            │  GET /agents/{host}/poll  (긴 폴링)                │ "이 번호를 이 프린터로"
                                            └── GET /jobs/{no}/image → jobs.submit → 윈도우 프린터 ◀┘
                                            └── POST /agents/heartbeat (3초: 프린터·상태·대기열·용지)
```

- 연결은 **모두 이 PC → 중앙**. 키오스크 PC 의 방화벽을 열 일도, 중앙에 이 PC 의 주소를 적을 일도 없다
- **연결 번호**: 토큰이 없으면 4자리 번호가 화면(중앙제어 탭의 '연결 번호' 칸 — 연결 키 바로 아래에 늘 있다 · 상태 줄)에 뜨고
  중앙에 알려진다 (예전엔 탭 맨 아래에 큰 상자로 붙어 창이 작으면 잘렸다 — 2026-10-26). 운영자가 중앙 대시보드의
  '키오스크 PC' 에서 이 PC 를 고르고 번호를 치면 이 PC 만의 토큰이 `config.json` `central_tokens`(중앙 ID 별)에 저장된다.
  중앙이 연결을 해제하면(401) 토큰을 버리고 다시 번호를 띄운다. (API 키 `central_api_key` 는 없앴다 — 적혀 있어도 읽지 않는다)
- **연결 키** (`central_join_key`, 중앙 대시보드 설정 탭 PC 칸의 **숫자 4자리**): 넣어 두면 번호 없이 붙는다. 키는 보내지 않는다 — 짝 맞추기(`app/pin_join.py`, SPAKE2 — 중앙과 같은 파일)로
  `POST /agents/join/start` · `/finish` 두 걸음, 중앙의 확인값이 맞을 때(그 중앙이 키를 알고, 찾아간 주소의 중앙)만 끝 걸음을 보내
  토큰을 받는다. 프린터 위치와 상관없이 같은 키. 키에 중앙 ID 가 없어 — 주소가 비었거나 저장된 주소에 `REDISCOVER_SECONDS`(45초)
  넘게 닿지 않으면 방송에서 예전에 붙었던 중앙을, 없으면 들리는 중앙을 차례로 짝 맞추기 해 보고 키를 아는 중앙에 붙는다 (키를 모르는
  중앙은 빼고). 화면에서 키를 새로 넣으면 토큰이 있어도 그 키로 다시 붙어 본다 (같은 네트워크의 다른 중앙으로 옮기기). 토큰은 중앙
  ID 별로 `central_tokens` 에. 거절은 중앙이 알려 주는 이유(`X-Central-Reason`)대로 — 틀린 키는 상태 '연결 키 확인 필요' 로 한 번만 묻고
  [저장] 을 기다린다(되풀이하면 잠긴다), 중앙이 연결 해제한 기기는 '중앙에서 연결 해제됨' 으로 30초마다 다시 묻고(대시보드의
  [다시 허용] 이면 붙는다), 잠김(429)은 '잠김'. 중앙에 닿지 않으면 '중앙에 닿지 않음'.
- **중앙인지 먼저 본다** (B6): 토큰 · 키 · 연결 번호를 보내기 전에 `GET /central/info?nonce=&host=` — 중앙은 늘 ID 와 '요청이 닿은
  주소'를 싣고, 그 PC 토큰으로 서명한다(`token_proof`). 없으면(404 · ID 없음 · 서명 없음) 중앙이 아니다 — 아무것도 보내지 않고 그
  주소는 다시 고르지 않는다. 서명하던 ID 가 서명하지 못하거나 다른 주소의 서명이면 가짜로 본다. ID 없는 방송도 듣지 않는다
- **실패한 지시**: 신호의 `after` 와 함께 `failed`(그 가운데 실패한 지시)를 싣는다 — 중앙이 결과를 기다리다 '넘긴 것'으로 둔 장이
  나중에 실패하면 중앙이 '완료' 가 아니라 '실패' 로 안다. `failed` 를 `finished` 보다 먼저 적고 `after` 다음에 읽어 틈이 없다
- **누락 · 두 장 막기**: 지시에 `ack` 가 실려 오면 뽑기 전에 `POST /agents/{host}/ack` — 409 면 버린다(중앙이 이미 다른 프린터로
  보냄). 끝낸 · 실패한 · 넘기던(spooling) 지시와 '빼 달라' 를 보낼 줄 폴더(`outbox`)의 `commands.json` 에 남기고 신호에 `boot` · `spooling` 을 싣는다. 중앙에 보낸 장 · 이 PC 에서 뽑은 장 · 들고 있는 장은 열쇠마다 같은 폴더에 남는다 (`app/ledger.py`).
  지시는 프린터마다 따로 처리(`_lane_loop`). 결과에 실패 단계(`stage`: download · queue · spool)
- **보낼 줄** (`app/outbox.py`, 설정과 같은 자리의 `outbox/` — 2.10.10 부터 `%LOCALAPPDATA%\CoreDotPrinter\outbox`): 받았을 수도 있을 때(시간 초과 · 리셋 · 5xx)와 넘기기만 하는 PC 가 중앙에 닿지 않을 때
  카드를 디스크에 들고 같은 `job_key` 로 다시 보낸다. 사이트에는 `job_id: pending-<열쇠>` (200). 프린터가 있는 PC 는 30초 뒤 직접
  뽑고 뽑은 **뒤에** '빼 달라'. 15분이 지나면 버린다. `GET /print-jobs/by-key/<열쇠>` — 사이트가 화면이 닫힌 장을 찾는다
- **기기 ID** (`device_id`, 처음 켤 때 만듦): 이름이 같은 PC 를 중앙이 가린다 — 중앙이 `-2` 같은 이름을 주면 그 이름을 쓴다
- **중앙 자동 찾기**: `central_url` 이 비어 있거나, 저장된 주소에 `REDISCOVER_SECONDS`(45초) 넘게 닿지 않거나, 그 주소가 중앙이
  아니었거나(가짜 포함) 연결 키와 맞지 않으면 중앙의 UDP 방송(38000)을 15초씩 듣는다. 고르는 차례(`pick_central`): 예전에 붙었던 중앙
  (`central_tokens` 의 ID) → 하나만 들리면 그것 → 연결 키가 있으면 여럿이어도 차례로 (키 없이 여럿이 들리면 붙지 않는다). 중앙이 아니었던 ·
  가짜였던 주소는 10분(`BAD_URL_SECONDS`) 고르지 않는다. 주소가 비어 있었으면 찾은 주소는 화면에 보이기만 하고 저장은 운영자가 한다
  (주소가 바뀌는 행사장에서 매번 찾게). **저장된 주소가 있는데** 방송에서 고른 중앙의 주소가 다르면 그 주소로 저절로 바꿔 저장한다
  (행사장을 옮김 · 중앙 PC 의 주소가 바뀜 — 로그 '중앙 주소가 바뀌었습니다'). 방송을 못 들으면 저장된 주소로 다시 해 본다
- **프린터 위치** (`central_role`): `agent` 프린터가 이 PC 에 — 신호에 프린터를 싣고 중앙의 지시로 인쇄 / `forward` 프린터가 중앙 PC 에 — 인쇄를 넘기기만 (신호에 프린터 없음, 지시 안 받음). `forward` 에서 중앙에 닿지 않거나 중앙이 못 받으면 이 PC 기본 프린터로 새지 않게 사이트에 503
- **누가 정하나**: 중앙제어를 끄면 이 프로그램이 전부(프린터 고르기·인쇄·상태·중복 거르기), 켜면 중앙이 정한다.
  중앙에 닿지 않거나 중앙이 그 종류를 못 뽑는다고 하면(`503` + `X-Central-Reason: no-printer`) 끈 것처럼 이 PC 에서 뽑는다.
  받았는지 모를 때(답이 늦음 · 그 밖의 5xx)는 보낼 줄에 들고 같은 열쇠로 다시 보내고, 프린터가 있는 PC 는 `OUTBOX_LOCAL_AFTER`(30초)
  뒤 이 PC 에서 뽑는다. 답을 못 받고 직접 뽑은 장은 다시 붙으면 `POST /print-image/withdraw` 로 알려 중앙 대기열에서 뺀다 (두 장 방지). 이 프로그램의 경고는 신호의 `logs` 로
  중앙 로그 탭에 간다 (`central.OUTBOX`, `[중앙제어]` 줄은 빼고)
- **전달**: 중앙에 연결된 동안 `/print-image` 는 이 PC 에서 뽑지 않고 중앙 큐로 넘긴다 (`central: true`, `print_no`).
  사이트의 꼬리표(용지 크기·`job_key`·`code`·`kiosk`·`replaces`)도 그대로 간다. 기다리는 상한은 `FORWARD_TIMEOUT`(12초, 연결·보내기·답
  각각) — 포토 사이트(`unist-startup-photo/src/print.ts`)는 첫 시도에 20초, 같은 열쇠로 다시 보낼 때 65초 기다린다. 첫 시도의 20초보다 짧게.
  `kind` 가 없으면 요청의 `printer` 값이 **별칭**일 때 그 별칭을 종류로 보낸다 — 별칭을 중앙의 종류 이름(포토카드·스티커·A4)과
  같게 두면 된다. 중앙에 닿지 않으면 로그를 남기고 **이 PC 에서 바로 인쇄**한다 (손님 앞에서 멈추지 않게).
  중앙이 거절하면(모르는 종류 등 4xx) 그대로 오류 — 설정 문제는 숨기지 않는다
- **지시 처리**: `print` 는 중앙에서 그림을 받아 이 프로그램의 큐(`jobs`)로 뽑는다 — 중앙이 지정한 용지(`devmode.with_paper`)와
  위치 보정(`offset`)은 그 인쇄에만. 윈도우 대기열의 문서명은 중앙이 지시에 실어 준 `title` 그대로 — `card-NNNN-<지시 ID 앞 6자리>`
  (없으면 `card-NNNN`), 다시 보낸 장 · 초기화 뒤 같은 번호가 옛 문서와 겹치지 않게. 윈도우 인쇄 작업 ID(`StartDocW`)를 결과의 `job_id` 와
  신호의 `printers[].jobs[].id` 로 알리고(기능 `job-id`), 중앙은 대기열의 문서를 그 ID 로 먼저 맞춘다 — 문서 이름을 바꾸는 드라이버여도
  "나왔다"를 판단한다.
  `test-print` 는 프린터 이름을 찍은 식별용 한 장
- 로그(`[중앙제어]`): 켜짐 · 중앙을 찾는 중/찾았습니다 · 연결 번호 · 연결 번호로 등록됨 · 연결됨 · 연결 끊김 · 지시 … 완료/실패 ·
  카드를 중앙으로 · 연결이 해제되었습니다 · 꺼짐. 서버를 켜기 전에도 보인다 (`server.attach_app_logging`)
- **[중앙제어 사용] 을 끄면 정리하고 끈다** (개편 C-5, `app/giveback.py`, 중앙 기능 `leave`): 새 장은 곧바로 이 PC 에서. 중앙이 알려 준 아직 프린터로 안 넘긴
  이 PC 의 장 가운데 이 PC 의 줄로 뽑을 수 있는 장(용지 크기·이름 — 기본 프린터로는 안 보낸다)만 돌려받아(`/agents/{host}/leave` →
  `…/return/hold` → 그림을 디스크에 → `…/return/take`) 이 PC 에서 뽑고, 맞는 줄이 없는 장은 중앙에 남긴다. 이미 넘긴 장은 끝을 알린 뒤(`DRAIN_SECONDS` 60초 상한)
  끊는다 — 링크 스레드가 "나 간다"(`/agents/{host}/bye`)를 보내 중앙 대시보드에서 바로 '끊김'. **다른 PC 의 프린터로 옮겨 가는 장은 없다**
  (중앙의 C-0: 장은 보낸 PC 의 프린터에만). 넘기기만 하는 PC · 그 기능이 없는 중앙 · 끊긴 상태면 바로 끊는다 (넘기기만 하는 PC 는
  끄기 전에 묻는다).
- **창을 닫으면(X) 바로 꺼진다** (사용자 결정 2026-10-24 — 예전엔 X 도 정리하고 끄기라 돌려받아 다 뽑을 때까지 최대 6분 창이 남아,
  작업 관리자로 끄게 됐다): 돌려받지 않는다. 이 PC 가 아직 받지 않은 장은 중앙에 그대로 있다가 이 PC 를 다시 켜면 이어서 뽑고, 그 전엔
  대시보드에서 다른 프린터로 옮길 수 있다 (켜짐 설정은 그대로). 중앙이 끊긴 사이 되찾아 이 PC 에서 뽑는 장이 큐에 있을 때만 그 장이
  나오기를 `LOCAL_WAIT_SECONDS`(30초)까지 기다린다 — X 를 한 번 더 누르면 묻고 바로 닫는다. 이 PC 를 중앙으로 쓰는 중이면 그 중앙도
  같이 끌지, 창만 내릴지 묻는다.
  끄고 바로 켜도 된다 — 켤 때마다 세대(`_gen`)를 올려 옛 스레드는 스스로 끝난다
- **두 장 방지**: 중앙의 지시를 이 PC 의 큐(`jobs`)가 `QUEUE_WAIT_SECONDS`(25초) 안에 못 잡으면(앞 작업에 막힘)
  `jobs.cancel()` 로 빼고 실패로 알린다 — 빼지 않으면 중앙이 다른 프린터로 보낸 뒤 이 큐가 나중에 찍는다.
  이미 그리기 시작한 장은 거둘 수 없으니 실패라 하지 않는다. 신호에는 "이 보고를 만들기 **전에** 끝낸 명령"(`after`)을
  실어 중앙이 그 보고의 대기열로만 '나왔다'를 판단하게 한다
- **기능 목록**: 중앙의 `GET /session` 의 `caps` 로 보낼 것 · 부를 것을 가린다 (용지 목록 줄이기 · 그림 들고 있기 · 정리하고 끄기 ·
  비상용 줄 · 직접 뽑은 장 빼기). 아직 못 물었으면 부를 것은 불러 보고, 줄이는 것은 줄이지 않는다
- **한 PC 에 하나**: 프린터 앱은 한 PC 에 하나만 켜진다 (이름 있는 뮤텍스) — 같은 PC 이름의 신호가 번갈아 덮이지 않게,
  자동 찾기 포트(UDP 38000)도 하나만 받는다

### 키오스크

- Chrome을 `--kiosk` + 전용 `--user-data-dir=%LOCALAPPDATA%\KogongjangKiosk\ChromeData`로 실행 (1.0.1 까지 `CoreDotKiosk`)
- GUI "시작 옵션" 칸(`kiosk_args`)에 적은 Chrome 옵션을 덧붙임 — 다음에 키오스크를 열 때 적용.
  기본 1칸, `+`로 최대 5칸까지 추가·`−`로 제거 (칸 수만큼 창 높이가 늘어남, 화면에 안 들어가면 추가를 막음). 칸마다 저장된 옵션 선택·저장·삭제.
  프로필 경로·확대율처럼 앱이 관리하는 옵션은 덮어쓸 수 없음 (종료 시 프로필 경로로 창을 찾기 때문)
- Chrome은 같은 프로필로 두 번째 실행되면 기존 인스턴스에 넘기고 즉시 종료하므로, 실행 전 기존 인스턴스를
  먼저 닫고, 종료 시에는 핸들과 무관하게 WMI(`Win32_Process`, 프로그램 안의 COM — PowerShell 을 띄우지 않는다)로 프로필 경로를
  가진 chrome.exe를 모두 정리
- 크롬 142 이상은 공개 사이트가 이 PC(localhost)를 부를 때 '로컬 네트워크 접근' 을 묻는다. 이 프로그램이 여는 키오스크 크롬은
  `--disable-features=LocalNetworkAccessChecks` 로 열어 묻지 않는다 (2.10.8 — 묻는 창이 안 뜨거나 한 번 막히면 조용히 실패해 인쇄가
  끊긴 키오스크가 있었다; 크롬 152 에서 확인). 사용자 시작 옵션의 `--disable-features` 와는 한 옵션으로 합친다 (크롬은 마지막 것만 씀).
  크롬 설정 · 정책(레지스트리)은 건드리지 않는다 — 예전 [크롬 허용 미리 하기] 는 관리자 권한으로 써 걷었다 (2026-10-24)

---

## 4. API

기본 주소 `http://localhost:8000`. Swagger UI는 `/docs`. CORS는 `*` (키오스크 웹앱 접근용).
처리 중 예기치 못한 예외도 500 `{"detail":"프린터 앱 안에서 오류가 났습니다 (…)"}` 에 CORS 헤더를 붙여 돌려준다 (1.0.2, `api.CatchErrors` —
CORS 안쪽). 예전엔 Starlette 가 가장 바깥에서 만든 500 에 CORS 헤더가 없어 사이트에는 '연결 못 함' 으로만 보였다.

| 메서드 | 경로 | 설명 | 주요 오류 |
|---|---|---|---|
| GET | `/health` | `{"status":"ok","app":"kogongjang-printer","version":"1.0.3"}` — `app` 은 1.0.1 까지 `"coredot-printer"` | |
| GET | `/printers` | `{"printers":[{name,is_default}],"default","count","default_printer":{name,alias,connected,custom_settings,paper},"aliases":{줄 이름:{printer,custom_settings,paper}}}` — `default`는 Windows 시스템 기본 프린터 이름, `default_printer`는 `printer` 없는 요청에 실제로 쓰이는 프린터(GUI 첫 줄, 없으면 `null`). `aliases`의 키는 그대로 `printer` 값으로 쓸 수 있는 줄 이름(별칭, 별칭을 비운 줄은 프린터 이름). `paper`=`{name,width_mm,height_mm,width_px,height_px,landscape,dpi}` | |
| POST | `/print-image` | multipart `file`(필수) `printer`(선택, 프린터 이름 또는 별칭) `kind`·`name`·`ref` · 사이트 꼬리표 `width_mm`·`height_mm`·`paper`·`job_key`·`code`·`kiosk`·`replaces`(선택) → `{status:"queued",file,printer,job_id,chosen_by}`. 프린터는 `printer` > **용지 크기**와 같은 용지로 정해 둔 줄(겹치면 `kind` 이름) > 첫 줄 (`app/routing.py`, 중앙과 같은 시험표 `tests/kind_rules.json`). 같은 `job_key` 는 한 번만(두 번째는 `duplicate:true` — 처음 답 그대로에 지금 진행 상태 `progress` 를 더한다. 다시 켠 뒤에도 하루 동안 `{status:"queued",job_id:"pending-<열쇠>",duplicate:true,progress:"unknown"}` 처럼 분명히 1.0.2); 중앙제어로 넘어가면 `printer:"중앙"`, `job_id:"central-<번호>"`, `print_no`, `kind`, `central:true`. `replaces` = 사이트의 [다시 인쇄]가 대신하는 앞 장(`central-<번호>` 또는 앞 장의 `job_key`) — 중앙으로 넘길 때만 싣고(64자), 중앙이 앞 장에 적어 아직 안 넘긴 앞 장은 큐에서 빼고 대시보드의 재출력을 막는다 (두 장 막기). 단독일 때는 쓰지 않는다. `back`(선택) = 뒷면 그림 — 앞 · 뒤를 한 작업 두 쪽으로 양면 (`duplex:true`). 중앙제어면 두 쪽짜리 TIFF 그대로 중앙으로 넘기고(2.10.13), 지시를 받은 PC 는 그 프린터가 양면을 못 하면 찍지 않고 실패로 돌려준다. `file` 은 PDF 도 된다 (2026-11-10) — 쪽마다 300dpi 그림으로, 두 쪽이면 1쪽 앞 · 2쪽 뒤의 양면 카드 (`back` 과 같다) | 400 프린터 없음/이미지 아님 · 양면 못 함(`X-Print-Reason: no-duplex`) · PDF 세 쪽 이상 · PDF 와 `back` 을 함께 · 413 >50MB · 503 대기열 20건 · 중앙이 거절하면 그 코드(400/409/413) 또는 502 |
<!-- 프린터 줄의 [시험]: app/infopage.py — 그 줄의 속성(용지)으로 줄 이름 · 윈도우 프린터 이름 · 별칭 · 용지 · 포트 · PC 를 찍은 한 장 -->
| GET | `/print-jobs/by-key/{job_key}` | `{job_id,status[,error]}` — 사이트의 열쇠로 장을 찾는다 (보내는 중에 화면이 닫혀 작업 번호를 못 받은 장). 1.0.2 부터 `status` 는 처음 답(queued)이 아니라 **지금 진행 상태** (`queued`/`printing`/`done`/`error`, 실패면 `error` 글). 첫 요청이 아직 처리 중이면 202 `{job_id:null,status:"processing"}`. 프로그램을 다시 켜기 전에 받은 장은 `{job_id:"pending-<열쇠>",status:"unknown",error}` (나왔는지 모름) | 404 받은 적 없음 |
| GET | `/status` | 관리자 화면(지역별)이 읽는 이 PC 의 상태 — `site{name,device_id,host}` · `network` · `printers[{printer,state,detail,queued,stalled_seconds,stuck,ok,problem,usb_status,usb_hint}]` (`usb_status` = USB 상태 바이트 원래 값 · 못 읽으면 null, 1.0.2) · `prints[{date,sent,failed}]`(90일, `failed` 에 받지 않은(400) 장도 센다 — 1.0.2) · **`last_reject`** `{at:ISO,reason}` 또는 `null` (마지막으로 받지 않은 장, 다시 켜면 null) · **`update`** `{version:"1.0.2", latest:"v1.0.3"\|null (마지막으로 본 공개 최신 판 — 지금과 같을 수도), ready:"v1.0.3"\|null (받아 두고 확인을 마친 판), downloading:bool, status:"한 줄", checked_at:ISO\|null (마지막으로 확인에 성공한 때)}` · `ok` · `checked_at`(유닉스 초). 막힘 글(`problem`)은 고정 — 얼마나는 `stalled_seconds` | |
| GET | `/print-jobs/{job_id}` | `{id,status:queued\|printing\|done\|error,file,printer,error}`. `central-<번호>` 는 중앙 작업(`print_no`, `central_status` 추가) | 404 · 502 (중앙에 닿지 않음) |
| GET | `/templates` | `{"templates":[{id,name,size,dpi,orientation,params:[{param,type,required}]}],"count"}` | |
| POST | `/print-template` | multipart `template`(=id) `printer` + 요소 파라미터(text/qr 문자열, image 파일·data URI ≤20MB — http(s) URL 은 설정 `template_remote_images: true` 일 때만, 1.0.2) | 400/404/413/503 |
| GET | `/preview-template` | 쿼리 `template`, `dpi`(72~300, 기본 150), 파라미터(이미지는 data URI · 켰을 때만 URL) → PNG | 400/404 |
| POST | `/close-kiosk` | `{status:"closed"\|"no_process"\|"error"}` | 403 (원격 제어 꺼짐 + 비루프백, 또는 원격 제어 꺼짐 + 웹 페이지 — `Origin` 이 있는데 `X-Kogongjang: 1` 이 없음, 1.0.2) |
| POST | `/shutdown` | 5초 뒤 Windows 종료 | 403 (동일) |

응답 형식을 바꾸면 공개 repo의 `dev/printer_mock.py`도 같이 고칩니다 (맥 개발자용 계약).

---

## 5. 설정 (`config.json`)

자리: `%LOCALAPPDATA%\KogongjangPrinter\config.json` (exe 위치와 상관없이. 1.0.1 까지 `%LOCALAPPDATA%\CoreDotPrinter` — 처음 켤 때 복사해 온다). 옛 판(≤2.10.9)은 exe 옆.

| 키 | 타입 | 기본 | 설명 |
|---|---|---|---|
| `port` | int | 8000 | 1024~65535 밖이면 기본값으로 대체 |
| `printer` | str | - | 기본 프린터 — GUI 프린터 설정의 첫 줄 (API 기본값) |
| `printer_rows` | list | [] | 프린터 줄 `[{alias, printer, devmode(base64), paper}]`. 첫 항목이 기본 프린터(`printer`와 같아야 하며, 어긋나면 `printer`를 따르고 그 줄의 속성은 버림). 요청마다 읽음. `devmode`는 이 PC의 드라이버에 묶여 있어 다른 PC로 옮기면 무시됨 (줄당 수십 KB) |
| `auto_start` | bool | false | Windows 로그인 시 자동 실행 + 서버 자동 시작 |
| `allow_external` | bool | false (1.0.2 — 전엔 true) | 켜면 0.0.0.0 바인드 (같은 네트워크의 다른 기기도), 끄면 127.0.0.1 (같은 PC 만). 적어 둔 값이 있으면 그 값 |
| `auto_update` | bool | true | 새 판을 1시간마다 받아 두고 켤 때 · 밤 시간대 · [지금 바꾸기] 로 바꾼다 (exe 실행일 때만) |
| `update_window` | str | `"22:00-05:00"` | 받아 둔 새 판을 밤에 저절로 바꾸는 시간대 (PC 시계, 자정 넘김 가능, 인쇄 대기열이 비고 마지막 인쇄 뒤 10분일 때). `""` 이면 끔. [고급 설정] 에서 고친다 |
| `update_repo` | str | `CoreDotToday/kogongjang-printer-v2` | 새 판을 볼 공개 릴리스 저장소 |
| `allow_remote_control` | bool | false | 다른 기기의 `/shutdown`·`/close-kiosk` 허용. 요청마다 읽음 |
| `template_remote_images` | bool | false | 템플릿 이미지 파라미터의 http(s) URL 을 이 PC 가 받아 오기 (1.0.2 부터 기본 끔 — SSRF). 요청마다 읽음 |
| `kiosk_url`, `saved_urls` | str, list | - | 키오스크 URL과 저장 목록 |
| `kiosk_auto_open` | bool | false | 서버 시작 시 Chrome 자동 열기 |
| `kiosk_zoom` | int | 100 | 50~300, `--force-device-scale-factor` |
| `kiosk_args` | list[str] | [] | Chrome 추가 시작 옵션 — GUI 입력 칸마다 하나 (한 칸에 공백으로 여러 개 가능, 공백 포함 값은 큰따옴표). 고정 옵션 뒤·URL 앞에 덧붙임. `--`로 시작하지 않는 값과 `--user-data-dir`·`--force-device-scale-factor`는 무시 |
| `saved_kiosk_args` | list[str] | [] | GUI '저장된 옵션' 목록 (`saved_urls`와 같은 역할) |
| `central_enabled` | bool | false | 중앙제어 — 켜면 시작과 함께 중앙에 붙는다 (서버 시작과 무관) |
| `central_url` | str | "" | 중앙 프린터앱 주소 (`http://192.168.0.10:8000`). 비우면 UDP 방송으로 찾음 |
| `central_host` | str | 컴퓨터 이름 | 중앙에 보이는 이 PC 이름 (영문·숫자·-·_, 32자). 같은 이름이 이미 있으면 중앙이 준 이름(`-2`)으로 바뀐다 |
| `central_role` | str | `agent` | 프린터 위치 — `agent` 이 PC 에 · `forward` 중앙 PC 에 (넘기기만) |
| `central_join_key` | str | "" | 연결 키 (숫자 4자리) — 중앙 대시보드 설정 탭에 보이는 것 (DPAPI 로 감춤 — 손으로 적은 평문도 읽고, 설정을 읽을 때 감춰 다시 저장한다) |
| `device_id` | str | (자동) | 이 PC 의 기기 ID — 프로그램이 만든다. 다른 PC 로 복사하지 말 것 |
| `device_machine` | str | (자동) | 그 기기 ID 를 만든 PC 의 지문 (sha256(MachineGuid\|PC 이름) 앞 16자). 지금 PC 와 다르면(설정째 옮김 · PC 이름 바꿈) 기기 ID · 중앙 토큰을 새로 한다 |
| `central_tokens` | dict | {} | 중앙 ID → {token, host, url, proof} — 연결 번호 · 연결 키로 받은 이 PC 의 토큰. 프로그램이 저장·삭제한다 (DPAPI 로 감춤 — 다른 PC 로 복사하면 빈칸) |
| `central_here` | bool | false | 이 PC 를 중앙으로 — 켜면 exe 옆 `중앙제어` 폴더의 central.exe 를 띄우고(`app/central_host.py`) 이 PC 의 중앙제어도 그 중앙에 붙는다 |
| `central_rows` | dict | {} | 프린터 이름 → 중앙이 그 줄에 적어 준 설정 {by, kind, kind_label, kind_paper_mm, kind_image_px, paper, offset, label}. 신호의 `printers[].row_settings` 로 다시 알려 중앙을 바꿔도 새 중앙이 같은 설정으로 시작한다 (B4). 프로그램이 저장 |
| `central_driver_settings` | dict | {} | 프린터 이름 → 중앙 대시보드의 '드라이버 설정' 으로 고른 설정 (DEVMODE base64). 중앙의 지시로 그 프린터에 뽑을 때는 이것만 쓴다 — 중앙의 용지 칸보다 먼저, 프린터 줄 속성과 따로 (2.10.11 — 그 전엔 줄이 없는 프린터만 여기, 줄이 있으면 그 줄에). 대시보드의 [지우기] (`driver-clear` 지시)로 지운다 |
| `central_driver_papers` | dict | {} | 프린터 이름 → 그 설정의 용지 `{name, width_mm, height_mm, landscape}` — 신호의 `printers[].central_driver` 로 중앙 화면에 (2.10.11) |
| `central_emergency` | dict | {} | 비상용 줄 묶음 {rev, kinds, printers} — 넘기기만 하는 PC 가 중앙에서 받은 중앙 PC 프린터 설정 사본 (`app/emergency.py`). 프로그램이 저장 |
| `central_emergency_choice` | dict | {} | 이 PC 의 프린터 → 비상용으로 고른 종류 (한 드라이버에 종류가 여럿일 때 화면에서). 비상이 끝나면 잊는다 |
| `fake_printers` | bool | false | 가짜 프린터 (부하 시험, 중앙제어 탭) — 켜 두면 다시 켜도 가짜. **행사 중에는 끌 것** ('완료' 인데 안 나온다) |
| `fake_print_seconds` | str | `"20-25"` | 가짜 프린터의 한 장 시간(초) — `"20-25"`(그 사이 아무 값) 또는 `"22"`. 화면에는 없고 손으로 적는다 |
| `fake_fault_rate` | float | 0.05 | 가짜 프린터에서 45초 '용지 없음'에 걸리는 장의 비율. 화면에는 없고 손으로 적는다 |

저장은 임시 파일 + `os.replace`로 원자적입니다 (키오스크 PC의 전원 차단 대비).

---

## 6. 로그와 진단

`%LOCALAPPDATA%\KogongjangPrinter\logs\` 에 기록된다 (1.0.1 까지 `CoreDotPrinter\logs`, 2.10.11 전엔 exe 옆). 거기 쓸 수 없으면 exe 옆.
기동이 실패하면 오류 창에 그 폴더가 적힌다.

| 파일 (`logs\`) | 내용 |
|---|---|
| `startup.log` | 기동 단계: start(환경 정보) → output redirected → imports ok → config ok → gui created → mainloop → exit/FATAL. 어느 단계에서 멈췄는지 바로 보인다. 256KB 넘으면 `.1`로 회전 |
| `error.log` | stderr. 시작 실패 traceback, `logging` WARNING 이상. 기동마다 새로 씀 |
| `error.log.1` | 직전 실행의 `error.log` (비어 있지 않았을 때만) |
| `server.log` (+`.1`~`.3`) | INFO. uvicorn 접근 로그(/health 제외)·앱 로그. 1MB마다 회전 |
| GUI 로그 창 | 최근 1,000줄 링 버퍼 — 서버 로그 + GUI 이벤트 |

`app.*` 로거는 GUI 로그·server.log에 핸들러를 붙이고 root로도 propagate해 WARNING은 error.log에도 남습니다.

---

## 7. 보안·제한 사항 (의도된 설계)

- **인증 없음.** 토큰 인증은 스코프 제외로 합의됨. 대신 `/shutdown`·`/close-kiosk`는 기본적으로 루프백 요청만 허용
- **같은 PC 의 웹 페이지도 `/shutdown`·`/close-kiosk` 를 못 부른다 (1.0.2).** 원격 제어가 꺼져 있으면(기본) `Origin` 헤더가 있는 요청
  (브라우저는 POST 에 늘 붙인다 — 출처를 숨기면 `null`)은 `X-Kogongjang: 1` 헤더가 있어야 받는다. 이 두 주소의 CORS 사전 요청(OPTIONS)은
  CORS 보다 바깥(`api.GuardPreflight`)에서 403 이라 브라우저 페이지는 그 헤더를 붙일 수 없다. curl · 스크립트처럼 `Origin` 없이 보내는
  같은 PC 의 프로그램은 그대로 된다. 키오스크 사이트(아이마음 · 장난감)는 이 두 주소를 부르지 않는다. 원격 제어를 켜면 예전처럼 다 받는다
- **CORS `*`.** 키오스크 웹앱이 어떤 오리진에서든 호출할 수 있어야 함
- **템플릿 이미지의 http(s) URL 은 기본 거절 (1.0.2).** 이 PC 가 대신 받아 오므로 아무 요청이 같은 망 · 이 PC 안의 주소(공유기 관리 화면 ·
  127.0.0.1 의 다른 서비스)를 두드리게 할 수 있었다(SSRF). 파일 업로드 · data URI 만 받는다. 설정 `template_remote_images: true` 로 켜면
  예전처럼 받아 온다 — 그때는 사설 IP 를 막지 않는다(행사장 LAN 의 이미지 서버가 정상 사용처). 크기 상한(20MB)
- 상한: 업로드 50MB, 대기열 20건, 미리보기 300dpi
- 실행 파일에 `pywin32` 등 Windows 전용 모듈이 묶이므로 WSL에서는 `app.api`·`app.gui`를 import할 수 없음

---

## 8. 테스트

`tests/`는 모두 stdlib unittest입니다 — 전부: `python -m unittest discover -s tests -t .` (Windows, `build_venv`).
가짜 중앙·가짜 프린터로 돌고, 진짜 인쇄·관리자 창은 띄우지 않습니다. `app.api`·`app.printing`을 부르는 시험(아래 †)은
FastAPI·PIL·pywin32가 있어야 해 WSL·Linux에서는 import에서 멈춥니다. 시험표: `tests/kind_rules.json`(종류·줄 고르기 — 중앙
`backend/tests/kind_rules.json`과 같다), `tests/contract.json`(약속 — 중앙 저장소 `contract/contract.json`의 사본),
`tests/golden_standalone.json`(단독 동작 정답).

| 파일 | 대상 |
|---|---|
| `test_config.py` | 기본값·영속화·손상 파일·포트 검증·원자 저장 · 외부 접속 기본 끔(1.0.2) |
| `test_updater.py` · `test_swap_script.py` | 새 판 확인 · 받기 · 지문 · 켤 때 교체 판단 · 밤 시간대(자정 넘김 · 빈 값 끔 · 조건 · 기록) · `/status` update 칸 · 1시간 확인 · [지금 바꾸기] · 교체 스크립트 |
| `test_update_rollback.py` | 새 판 켜짐 표시(`/health`) · 되돌린 판 건너뛰기 · 나눠 내보내기(기기 칸 · 24시간) · 교체 스크립트의 기다림 · 되돌리기 (글자로) |
| `test_api_guard.py` | `/shutdown` · `/close-kiosk` — 웹 페이지(`Origin`) 거절 · 사전 요청 거절 · 프로그램은 그대로 · 처리 중 예외 500 에도 CORS 헤더 (ASGI 로 바로 부름) |
| `test_print_answers.py` | 받지 않은 장(400)도 실패로 세기 · `last_reject` · by-key 지금 상태 · 다시 켠 뒤 `duplicate` |
| `test_gui_update.py` | 화면의 [업데이트 확인] · [지금 바꾸기] (창은 띄우지 않음) |
| `test_jobs.py` | 상태 전이·임시 파일 삭제·완료 작업 trim·워커 스레드·대기열 상한·drain·작업별 드라이버 설정 전달 |
| `test_template.py` | 스키마 검증·기본값·data/ 우선·경로 조작 방지·저장 라운드트립 · 이미지 URL 기본 거절(설정으로 켬) |
| `test_kiosk.py` | subprocess mock — 재실행 시 이전 핸들 종료, 죽은 핸들에도 프로필 정리 (WMI 결과는 가짜, Windows 에선 진짜 WMI 조회도 — 다른 프로그램은 띄우지 않음) |
| `test_aliases.py` | 프린터 줄 정리(형식 오류 무시, 첫 줄 유지)·요청 해석(별칭은 그 줄, 프린터 이름은 별칭 없는 줄 우선, 대소문자 무시)·검증(별칭 선택, 같은 프린터의 줄 이름 중복 · 실제 이름과 충돌, 다른 프린터끼리는 같은 별칭 — 2.10.11) |
| `test_devmode.py` | 설정 덩어리 헤더 해석·일관성·드라이버 일치 검사·base64. Windows에서는 Microsoft Print to PDF로 꺼내기→방향 변경→적용 왕복 |
| `test_touch.py` | 마우스 메시지가 터치에서 왔는지 판정(터치·펜·마우스 구분), 비Windows에서 무동작 |
| `test_usbport.py` | USB 포트 이름 규칙, 미연결 판정(가상·네트워크 포트 제외, 풀링, 조회 실패 시 판단 보류), USB 상태 바이트(가짜 kernel32 겹친 I/O — 열기 실패 · IOCTL 실패 → None + 오류 번호, 핸들 닫기, 답 없는 요청 취소, 1284 기종, 64비트 구조체 크기), 예외 · 시간 초과는 한 번만 WARNING |
| `test_livequeue.py` | 줄의 대기열 → 지금 쓸 대기열 (1.0.3) — 꽂힘 · 뽑힘 · 지워짐(꼬리표 떼기) · 다른 드라이버 · 여럿 · 다른 줄이 씀 · USB 아닌 포트 · 조회 실패 · 풀링 · 대소문자, 비Windows, 로그는 바뀔 때만 |
| `test_chromepolicy.py` | 카메라 정책 — origin 뽑기, 비어 있는 값 번호 고르기, 이미 있음 · 거절 · 실패, 가짜 winreg 로 읽기 |
| `test_gui_resize.py` | 창 크기 조절 — 다시 그리기를 멈춘 뒤 한 번만, 창 자신의 Configure 만, 스크롤 막대 update_idletasks 막기 |
| `test_netutil.py` | 내부 IP 폴백 |
| `test_entry.py` | argv0 정규화, error.log 회전, 중복 실행 감지 (새 이름 · 옛 이름 둘 다) |
| `test_migrate.py` | 1.0.2 옮겨 오기 — 옛 폴더 `CoreDotPrinter` 의 설정 · 인쇄 기록을 처음 한 번 복사, 옛 폴더는 그대로 |
| `test_autostart.py` | 자동 실행 새 이름 · 옛 이름 등록은 이 exe 일 때만 옮기고 지움 |
| `test_build_release.py` | exe · 자산 이름, 시작 화면 그림, 릴리스 설명 |
| `test_diag.py` | 기동 진단 — 로그 폴더(`%LOCALAPPDATA%\KogongjangPrinter\logs`, 못 쓰면 exe 옆) · exe 옆 옛 로그 옮기기, startup.log 단계·회전, error.log 회전·stderr Tee, 스플래시 내리기, 8.3 짧은 이름의 Tcl/Tk 경로 |
| `test_changelog.py` | 릴리스 노트 파서·형태 |
| `test_routing.py` † | 요청 → 프린터 줄 (용지 크기 먼저, 겹치면 이름, 엇갈리면 이름 + 경고) — `kind_rules.json`, 줄 별칭의 다른 이름 |
| `test_infopage.py` | 프린터 줄 [시험] 한 장의 내용 |
| `test_standalone_golden.py` † | 단독(중앙제어 꺼짐) 동작의 정답 — 사이트가 받는 답·job_id·고른 프린터·문서 이름을 `golden_standalone.json`에 고정 (일부러 바꾸면 `GOLDEN_UPDATE=1`) |
| `test_central.py` | 중앙제어 — 가짜 중앙·가짜 프린터로 연결 번호 → 토큰 저장 → 신호, 저장된 토큰은 번호 생략, 해제(401)되면 다시 번호, 인쇄·시험 인쇄 지시와 결과 보고, 끊김 뒤 재연결, 사이트 카드 전달(연결 안 됨/거절 구분), 용지만 바꾼 DEVMODE |
| `test_central_roles.py` † | 프린터 위치 — 이 PC 에(대행) / 중앙 PC 에(넘기기만) |
| `test_join_key_link.py` | 연결 키(숫자 4자리) — 짝 맞추기(키는 안 보냄), 여럿이 들리면 차례로, 겹치는 이름은 중앙이 정함 |
| `test_link_states.py` | 화면 상태와 거절 이유 (틀린 키·연결 해제됨·닿지 않음), 신호의 `failed` |
| `test_identity.py` † | PC 신원 (B6) — DPAPI 로 감춘 토큰·키, 기기 지문, 모르는 중앙·가짜 중앙에 키·토큰을 넘기지 않음 |
| `test_contract.py` † | 중앙·코어닷프린트·포토 사이트 사이의 약속(`contract.json`) — 값과 순서, 옆 폴더에 중앙 저장소가 있으면 두 사본이 같은지 |
| `test_papers_trim.py` | 신호에 용지 목록을 바뀔 때만 (D1-9, 중앙 기능 `papers-kept`) |
| `test_row_settings.py` | 중앙이 정한 프린터 설정을 줄에 적고 새 중앙에 알림 (B4), 다른 중앙의 키로 바꾸기 전 점검 |
| `test_image_cache.py` | 넘긴 장의 그림으로 다시 받지 않고 뽑기 (D1-8 — probe, 410 이면 안 뽑음) |
| `test_ack_journal.py` | 뽑기 전 ack(409 면 버림), 디스크 지시 일지(끝냄·실패·넘기는 중·'빼 달라'), 실패 단계 |
| `test_outbox.py` † | 보낼 줄 — 받았는지 모를 때·넘기기만 하는 PC 가 닿지 않을 때 들고 있다 다시 보냄 |
| `test_ledger.py` † | 기록 한 폴더 (D1-5) — `commands.json`, 바로 보낸 장도 디스크에, 중앙 번호로 찾기 |
| `test_direct_print_flow.py` † | 받았을 수도 있는 장 → 직접 뽑음 → 다시 켜져도 '빼 달라' 까지 한 흐름 |
| `test_reanalysis.py` † | 다시 분석 (2.10.5) — 누락·두 장이 숨어 있던 곳 |
| `test_review_d1.py` | 중앙 개편 D1 끝 검토에서 찾은 것 (일지 합치기, 중앙이 바뀌면 기능 목록을 지움 등) |
| `test_giveback.py` † | 정리하고 끄기·돌려받기 (C-5) — 맞는 줄로만, 디스크에 적은 뒤 take, take 뒤 뽑기, 켤 때 이어서 |
| `test_entrusted.py` † | 맡긴 장 되찾기 (C-6) — 그림 남기기, 중앙이 3분 안 닿으면 내놓기, 고른 장만 뽑고 '빼 달라' |
| `test_emergency.py` † | 비상용 줄 (16-12) — 같은 드라이버의 프린터를 옮겨 꽂으면 켬, 중앙이 그 종류를 다시 뽑을 수 있으면 끔 |
| `test_driver_dialog.py` | 중앙의 '드라이버 설정 창 열기' (C-7) — 인쇄 줄과 따로, 시간 상한 · 중앙의 드라이버 설정이 먼저 (용지 칸보다, 줄 속성은 안 봄) · 못 쓰게 된 설정 · 지우기 · 신호의 용지 (2.10.11) |
| `test_c_recheck.py` † | C 재검증 — 멈춤·다시 켬을 단계마다 넣어 본 것 (큐에 넣은 채 꺼진 돌려받은 장 등) |
| `test_central_host.py` | 이 PC 를 중앙으로 — 받기(크기·해시)·띄우기·지켜보기·다시 띄우기·끄기, `중앙제어` 폴더 하나 · 10-28 전 판까지의 자리(exe 옆 central.exe · 중앙데이터)에서 옮기기 · 못 옮기면 예전 자리 (가짜 서버·가짜 프로세스, 게시 안 함) |
| `test_fake_printers.py` | 가짜 프린터 (부하 시험) — 걸리는 시간·'용지 없음'·신호 mode simulate |
| `test_gui_code.py` | 중앙제어 탭의 연결 번호 칸 — 번호는 늘 있는 칸에, 없어지면 칸은 남긴 채 비움 (창은 띄우지 않음) |
| `test_firewall.py` | 방화벽 상태 읽기 — 규칙으로 허용/막힘/없음, 화면 문구, 진짜 방화벽 읽기 (다른 프로그램을 띄우지 않음 · 바꾸지 않음) |

win32·PIL 경로(`printing`의 실제 인쇄, `autostart`, `compose`, `gui`)는 자동 테스트가 없습니다 (`api`는 `printing`을 가짜로 바꿔 시험한다).
릴리스 전 공개 repo `docs/smoke-test.md`의 체크리스트를 Windows 실기에서 수행합니다.

### CI (`.github/workflows/ci.yml`)

- `main` push·PR: `windows-latest`에서 unittest + `app.api`/`app.gui`/`app.printing`/`app.autostart` 전체 import
- `v*` 태그 push 또는 수동 실행: Nuitka 빌드 후 `KogongjangPrinter-<판>.exe` · 옛 이름 사본 `CoreDotPrinter-<판>.exe` 아티팩트 업로드
- `v*` 태그면 이어서 **GitHub 릴리스**(그 태그, Latest)를 만들고 두 exe 를 붙인다 — 이미 있으면 자산만 덮어쓴다. 자산 지문(digest)이 없으면 실패

---

## 9. 릴리스 절차

1. `app/__init__.py`의 `VERSION`과 `app/changelog.py`의 `CHANGELOG` 맨 위 항목 갱신 (`[추가]`/`[수정]`/`[개선]`/`[변경]` 태그는 GUI에서 색상으로 표시됨)
2. 커밋 · `main` 푸시
3. **태그만 올리면 된다**: `git tag -a v<판> -m "…" && git push origin v<판>` — CI(`.github/workflows/ci.yml`)가 시험 → Nuitka 빌드 →
   GitHub 릴리스 `v<판>`(제목 "코끼리공장 프린터 <판>", Latest)를 만들고 `KogongjangPrinter-<판>.exe` 와 같은 파일의
   `CoreDotPrinter-<판>.exe`(0.0.9 ~ 1.0.1 의 자동 업데이트가 찾는 이름)를 붙인다. 설명은 `app/changelog.py` 의 그 판, 없으면 태그 메시지
   - 태그와 `VERSION` 이 다르면 릴리스를 만들지 않고 실패한다
   - 그 태그의 릴리스가 이미 있으면 자산만 덮어쓴다 (`--clobber`)
   - 업데이터는 자산 지문(SHA256 digest)이 있어야 받는다 — CI 가 릴리스 뒤 digest 가 붙었는지 확인한다
   - 자산은 ASCII 이름이어야 한다 (한글 자산명은 GitHub이 `default.exe`로 바꿈)
4. 키오스크 PC 는 1시간 안에 받아 두고, 다음에 켤 때 · 그날 밤 시간대(기본 22~05시, 인쇄가 10분 없을 때) · 화면의 [지금 바꾸기] 로 바뀐다

---

## 10. 커밋 관례

- 한 줄 한국어 메시지, 접두어 `feat:` / `fix:` / `refactor:` / `chore:` / `docs:`
- 리뷰 반영 커밋은 "(코드리뷰 반영)" 표기
- 이 저장소의 커밋에는 Co-Authored-By 트레일러를 넣지 않음
- 문서·모의 서버 변경은 공개 repo에서 별도 커밋

---

## 11. 자주 겪는 문제

| 증상 | 원인·조치 |
|---|---|
| WSL에서 `python3 printer_server.py` 실패 | Windows 전용. 테스트만 가능 |
| 빌드가 `.pdb` FATAL로 실패 | `--zig` 사용 흔적. MSVC 또는 MinGW64(자동 다운로드) 사용 |
| `config.json`이 `src\src\config.json`에 생김 | 옛 버그. `_normalize_argv0`로 해결됨 (`test_entry.py` 회귀 테스트) |
| 실행 즉시 "이미 켜져 있습니다" | 같은 포트의 다른 프린터 앱(이 프로그램 · 원래 코어닷프린터). 작업 관리자에서 `KogongjangPrinter*.exe` · `CoreDotPrinter*.exe` 확인 |
| 디펜더가 막아 안 켜짐 / '윈도우 설정 변경' 경고 | 관리자 권한으로 방화벽 · 크롬 정책을 바꾸던 옛 판(2026-10-24 전). 지금 판은 설정을 바꾸지 않는다 — Windows 보안 → 보호 기록에서 그 항목을 [복원] 하고 `%LOCALAPPDATA%\KogongjangPrinter\<버전>` 을 지운 뒤 새 exe 로 |
| 다른 PC 가 이 PC(중앙)에 못 붙음 | 처음 켤 때 뜬 방화벽 창에서 [허용] 을 안 눌렀거나 네트워크 종류가 다름 (공용 네트워크면 공용도 체크). 중앙제어 탭의 방화벽 줄 → [방화벽 설정 열기] 에서 central.exe · 프린터서버.exe 체크 |
| 더블클릭해도 아무것도 안 뜸 | `startup.log`가 없으면 Python 시작 전 실패(백신·AppLocker·압축 해제). cmd에서 exe를 실행하면 부트스트랩 오류가 콘솔에 보임. `%LOCALAPPDATA%\KogongjangPrinter\<버전>` 폴더를 지우면 다시 풀어 씀 |
| `/close-kiosk`가 `no_process`인데 창이 남음 | v2.8.0 이전 동작. 프로필 경로로 찾아 정리해 해결됨 (지금은 WMI) |
| `키오스크 프로세스 정리 실패: [WinError 6] 핸들이 잘못되었습니다` | v2.9.0 버그. 콘솔 없는 exe에서 `subprocess.run`에 `stdin`을 생략해 무효 핸들을 복제하다 실패. 출력만 캡처하는 호출에는 `stdin=subprocess.DEVNULL`을 함께 지정할 것 |
| 터치로 입력 칸을 눌러도 화면 키보드가 안 뜸 / 길게 눌러도 반응 없음 | v2.9.0 이전 동작. Tk는 터치를 마우스 클릭으로만 받아 Windows가 입력 칸으로 인식하지 못한다. `touch` 모듈이 터치일 때 직접 터치 키보드를 띄우고(입력 칸 밖을 터치하면 내림), 오른쪽 클릭에 편집 메뉴를 단다 |
| 드롭다운을 다시 눌러도 계속 열림 | v2.9.0 이전 동작. Windows는 메뉴 바깥 클릭으로 메뉴를 닫은 뒤 그 클릭을 아래 위젯에 그대로 넘겨 다시 열렸다. 닫힌 직후의 열기 요청을 무시한다 (`make_dropdowns_toggle`) |
| 뽑아 둔 USB 프린터가 '준비됨'으로 표시됨 | v2.9.0 이전 동작. 스풀러 상태를 믿지 않고 `usbport`의 PnP 조회로 연결 여부만 표시하도록 변경 (초록/빨강) |
| 다른 기기에서 `/shutdown` 403 | 기본 동작. GUI "원격 제어 허용" 체크 |
