# 코어닷투데이 프린터 API 서버 — 소스

Windows PC의 로컬 프린터를 HTTP API로 노출하는 데스크톱 앱의 소스 저장소입니다.
customtkinter GUI 런처와 FastAPI 서버를 Nuitka로 단일 `프린터서버.exe`에 묶어 배포합니다.

- **플랫폼:** Windows 10/11 전용 (`win32print`, `winreg` 사용 — Linux/WSL에서는 실행 불가, 순수 로직 테스트만 가능)
- **언어:** 한국어 (UI·문서·파일명·주석)
- **배포:** [공개 저장소 Releases](https://github.com/CoreDotToday/coredot-printer/releases)에 `CoreDotPrinter-<태그>.exe` 하나만 올림 (대상 PC에 Python 불필요)
- **현재 버전:** `app/__init__.py`의 `VERSION` (릴리스 노트는 `app/changelog.py`)

> 이 저장소는 비공개입니다. 사용자 문서(help.md·CHANGELOG.md), 설계/계획 문서(`docs/superpowers/`),
> 스모크 테스트 체크리스트, 맥·리눅스용 모의 서버(`dev/printer_mock.py`)는
> 공개 저장소 [coredot-printer](https://github.com/CoreDotToday/coredot-printer)에 있고,
> 이 저장소는 그 공개 저장소의 `src/` 폴더에 체크아웃되어 쓰입니다 (공개 repo는 `src/`를 gitignore).

---

## 1. 빠른 시작

### 소스로 실행 (Windows)

```bat
python -m venv build_venv
.\build_venv\Scripts\activate
pip install -r requirements.txt
python printer_server.py
```

- `config.json`, `data/`, `error.log`, `server.log`는 **실행 파일(또는 스크립트) 옆**에 생깁니다.
- 프로젝트 루트에서 `python src/printer_server.py`로 실행해도 경로가 `src/` 기준으로 잡힙니다 (`_normalize_argv0`).

### 단위 테스트 (Windows·WSL·Linux 모두 가능)

```bash
python3 -m unittest discover -s tests -v
```

pytest·외부 패키지 없이 stdlib `unittest`만 씁니다. WSL에는 PIL·FastAPI·pywin32가 없어도 되도록
테스트 대상은 순수 로직 모듈로 한정되어 있습니다 (아래 [8. 테스트](#8-테스트) 참고).

### 실행 파일 빌드 (Windows)

```bat
.\build_venv\Scripts\activate
python build_release.py
```

- 결과: `dist/프린터서버.exe` → `release/프린터서버.exe`, `release/CoreDotPrinter-<major.minor>.exe` 복사
- Nuitka `--mode=onefile`, `--enable-plugin=tk-inter`, 번들 자산 `assets/` 포함. 첫 빌드는 수 분 소요
- 콘솔 모드 `attach`: 더블클릭이면 콘솔 없음, cmd에서 실행하면 그 창에 출력이 붙음
- 압축 해제 폴더 고정 `%LOCALAPPDATA%\CoreDotPrinter\<버전>`: 한 번만 풀고 재사용 (두 번째 실행부터 즉시 기동)
- 빌드 시 PIL로 `dist/splash.png`를 생성해 onefile 스플래시로 사용 (창 생성 시 `app.diag`가 내림)
- **`--zig`는 쓰지 않습니다.** zig 링커가 `.pdb`를 만들어 onefile 빌드가 FATAL로 실패합니다
  (공개 repo `docs/nuitka-customtkinter-guide.md`)
- 새 패키지를 추가하면 보통 `build_release.py`의 `--include-package` 목록에도 넣어야 합니다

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
  printing.py          [win32] 프린터 열거·상태 비트 해석·여백 없는 인쇄 (DC 음수 오프셋)
  autostart.py         [win32] HKCU Run 레지스트리 등록/해제, exe 경로 변경 시 자동 갱신
  kiosk.py             Chrome 키오스크 실행/종료 (전용 프로필 디렉토리, PowerShell로 잔여 프로세스 정리)
  template.py          템플릿 JSON 로드·검증·저장·자산 탐색 (PIL 비의존 — WSL 테스트 가능)
  compose.py           PIL+qrcode 조판 렌더러 (텍스트 줄바꿈/축소, cover/contain 이미지, QR, EXIF 회전)
  api.py               FastAPI 엔드포인트, 사전 검증, 업로드 제한, 원격 제어 보호, GUI 선택 프린터 상태
  server.py            uvicorn 백그라운드 래퍼 (started 감지, join 기반 stop, /health 로그 필터, server.log)
  gui.py               customtkinter 런처 — [기본]/[템플릿] 탭, 프린터 상태 백그라운드 조회, 템플릿 레이아웃 편집기
  netutil.py           내부 IP 조회 (UDP 라우팅 → 호스트명 폴백)
  changelog.py         릴리스 노트 데이터 (GUI 릴리스 노트 창이 읽음)
assets/                번들 자산 — templates/*.json, backgrounds/*.png, fonts/*.ttf (exe에 포함)
tests/                 unittest (순수 로직만)
build_release.py       Nuitka 빌드 스크립트
requirements.txt       고정 버전 의존성 (런타임 + 빌드)
.github/workflows/ci.yml  GitHub Actions — Windows 테스트·빌드
```

런타임 생성물(커밋 금지, `.gitignore` 처리됨): `config.json`, `data/`, `error.log*`, `server.log*`,
`build_venv/`, `dist/`, `release/`.

---

## 3. 동작 개요

### 기동 순서 (`printer_server.py` → `gui.PrinterAPILauncher`)

1. `sys.argv[0]` 절대 경로화 → exe 폴더로 `chdir` → `startup.log`에 "start" + 환경 정보 기록
2. 이전 `error.log`를 `error.log.1`로 보존하고 stderr를 새 `error.log`로 (콘솔이 있으면 양쪽에, 라인 버퍼링)
3. `config.port`로 `GET /health` 프로브 → 응답에 `"coredot-printer"`가 있으면 "이미 실행 중" 경고 후 종료
   (남의 서비스가 포트를 쓰는 경우엔 GUI를 띄워 포트를 바꿀 수 있게 함)
4. GUI: `data/`에 번들 기본 자산 1회 복사 → 설정 복원 → 인쇄 워커 기동 → 프린터 목록 백그라운드 조회
5. `auto_start`가 켜져 있으면 레지스트리 경로를 현재 exe로 갱신하고 0.5초 뒤 서버 자동 시작

### 서버 시작/중지 (`gui` ↔ `server.UvicornServer`)

- 바인드 호스트: `allow_external`이 참이면 `0.0.0.0`, 아니면 `127.0.0.1` (재시작 시 적용)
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

- 프린터 우선순위: 요청 `printer` > GUI 선택 > Windows 기본
- 사전 검증(프린터 존재, 이미지 유효성, 크기)에 실패하면 큐에 넣기 전 4xx
- 여백 없는 인쇄: 물리 여백만큼 음수 오프셋으로 그려 용지 전체에 **늘려서** 출력. 종횡비 보정은 의도적으로 하지 않음 (설계 합의)

### 템플릿 조판

- 템플릿 = `data/templates/<id>.json` (없으면 번들 `assets/templates/`). `id`는 파일명 스템, `name`은 표시용
- 요소 타입: `text`(폰트·pt·정렬·자동 줄바꿈·박스 초과 시 1pt씩 축소, 최소 8pt), `image`(cover/contain·테두리), `qr`
- 좌표는 mm. 렌더 시 `dpi`로 px 변환. 미리보기와 인쇄가 같은 `compose.render` 경로
- 폰트·배경은 `data/<kind>/` 우선, 번들 `assets/<kind>/` 폴백. 파일명은 경로 요소 없는 순수 이름만 허용
- GUI [템플릿] 탭의 편집기는 작업 사본(deepcopy)을 수정하고 300ms 디바운스로 72dpi 미리보기를 갱신,
  저장 시 `template.save_template`로 `data/templates/<id>.json`에 원자적 기록 → API에 즉시 반영
- 스키마 상세: 공개 repo `docs/superpowers/specs/2026-07-19-template-printing-design.md`

### 키오스크

- Chrome을 `--kiosk` + 전용 `--user-data-dir=%LOCALAPPDATA%\CoreDotKiosk\ChromeData`로 실행
- Chrome은 같은 프로필로 두 번째 실행되면 기존 인스턴스에 넘기고 즉시 종료하므로, 실행 전 기존 인스턴스를
  먼저 닫고, 종료 시에는 핸들과 무관하게 PowerShell(`Get-CimInstance Win32_Process`)로 프로필 경로를 가진
  chrome.exe를 모두 정리

---

## 4. API

기본 주소 `http://localhost:8000`. Swagger UI는 `/docs`. CORS는 `*` (키오스크 웹앱 접근용).

| 메서드 | 경로 | 설명 | 주요 오류 |
|---|---|---|---|
| GET | `/health` | `{"status":"ok","app":"coredot-printer","version":"2.8.0"}` | |
| GET | `/printers` | `{"printers":[{name,is_default}],"default","count"}` | |
| POST | `/print-image` | multipart `file`(필수) `printer`(선택) → `{status:"queued",file,printer,job_id}` | 400 프린터 없음/이미지 아님 · 413 >50MB · 503 대기열 20건 |
| GET | `/print-jobs/{job_id}` | `{id,status:queued\|printing\|done\|error,file,printer,error}` | 404 |
| GET | `/templates` | `{"templates":[{id,name,size,dpi,orientation,params:[{param,type,required}]}],"count"}` | |
| POST | `/print-template` | multipart `template`(=id) `printer` + 요소 파라미터(text/qr 문자열, image 파일·URL·data URI ≤20MB) | 400/404/413/503 |
| GET | `/preview-template` | 쿼리 `template`, `dpi`(72~300, 기본 150), 파라미터 → PNG | 400/404 |
| POST | `/close-kiosk` | `{status:"closed"\|"no_process"\|"error"}` | 403 (원격 제어 꺼짐 + 비루프백) |
| POST | `/shutdown` | 5초 뒤 Windows 종료 | 403 (동일) |

응답 형식을 바꾸면 공개 repo의 `dev/printer_mock.py`도 같이 고칩니다 (맥 개발자용 계약).

---

## 5. 설정 (`config.json`)

| 키 | 타입 | 기본 | 설명 |
|---|---|---|---|
| `port` | int | 8000 | 1024~65535 밖이면 기본값으로 대체 |
| `printer` | str | - | GUI에서 선택한 프린터 (API 기본값) |
| `auto_start` | bool | false | Windows 로그인 시 자동 실행 + 서버 자동 시작 |
| `allow_external` | bool | true | 0.0.0.0 바인드 (끄면 127.0.0.1) |
| `allow_remote_control` | bool | false | 다른 기기의 `/shutdown`·`/close-kiosk` 허용. 요청마다 읽음 |
| `kiosk_url`, `saved_urls` | str, list | - | 키오스크 URL과 저장 목록 |
| `kiosk_auto_open` | bool | false | 서버 시작 시 Chrome 자동 열기 |
| `kiosk_zoom` | int | 100 | 50~300, `--force-device-scale-factor` |

저장은 임시 파일 + `os.replace`로 원자적입니다 (키오스크 PC의 전원 차단 대비).

---

## 6. 로그와 진단

exe 옆 폴더에 쓸 수 없으면(Program Files·네트워크 드라이브) `%LOCALAPPDATA%\CoreDotPrinter\`에 기록된다.

| 파일 (exe 옆) | 내용 |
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
- **CORS `*`.** 키오스크 웹앱이 어떤 오리진에서든 호출할 수 있어야 함
- **원격 이미지 URL의 사설 IP 차단 없음.** 행사장 LAN의 이미지 서버가 정상 사용처. 크기 상한(20MB)만 둠
- 상한: 업로드 50MB, 대기열 20건, 미리보기 300dpi
- 실행 파일에 `pywin32` 등 Windows 전용 모듈이 묶이므로 WSL에서는 `app.api`·`app.gui`를 import할 수 없음

---

## 8. 테스트

`tests/`는 모두 stdlib unittest이며 Windows 없이 돌아갑니다.

| 파일 | 대상 |
|---|---|
| `test_config.py` | 기본값·영속화·손상 파일·포트 검증·원자 저장 |
| `test_jobs.py` | 상태 전이·임시 파일 삭제·완료 작업 trim·워커 스레드·대기열 상한·drain |
| `test_template.py` | 스키마 검증·기본값·data/ 우선·경로 조작 방지·저장 라운드트립 |
| `test_kiosk.py` | subprocess mock — 재실행 시 이전 핸들 종료, 죽은 핸들에도 프로필 정리 |
| `test_netutil.py` | 내부 IP 폴백 |
| `test_entry.py` | argv0 정규화, error.log 회전, 중복 실행 감지 |
| `test_changelog.py` | 릴리스 노트 파서·형태 |

win32·PIL 경로(`printing`, `autostart`, `compose`, `api`, `gui`)는 자동 테스트가 없습니다.
릴리스 전 공개 repo `docs/smoke-test.md`의 체크리스트를 Windows 실기에서 수행합니다.

### CI (`.github/workflows/ci.yml`)

- `main` push·PR: `windows-latest`에서 unittest + `app.api`/`app.gui`/`app.printing`/`app.autostart` 전체 import
- `v*` 태그 push 또는 수동 실행: Nuitka 빌드 후 `release/*.exe` 아티팩트 업로드

---

## 9. 릴리스 절차

1. `app/__init__.py`의 `VERSION`과 `app/changelog.py`의 `CHANGELOG` 맨 위 항목 갱신 (`[추가]`/`[수정]`/`[개선]`/`[변경]` 태그는 GUI에서 색상으로 표시됨)
2. 공개 repo `CHANGELOG.md`에 같은 내용을 `## v<버전> (날짜)` 섹션으로 추가 — 게시 스크립트가 이 섹션을 릴리스 노트로 씀
3. Windows에서 스모크 테스트 → `python build_release.py`
4. 이 저장소와 공개 repo를 모두 커밋·푸시
5. 공개 repo에서 `scripts/publish_release.sh --dry-run` 확인 후 `scripts/publish_release.sh`
   (태그는 두 자리 `major.minor`, 자산은 `CoreDotPrinter-<태그>.exe` — 한글 자산명은 GitHub이 `default.exe`로 바꿈)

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
| 실행 즉시 "이미 실행 중" | 같은 포트의 다른 인스턴스. 작업 관리자에서 `프린터서버.exe` 확인 |
| 더블클릭해도 아무것도 안 뜸 | `startup.log`가 없으면 Python 시작 전 실패(백신·AppLocker·압축 해제). cmd에서 exe를 실행하면 부트스트랩 오류가 콘솔에 보임. `%LOCALAPPDATA%\CoreDotPrinter\<버전>` 폴더를 지우면 다시 풀어 씀 |
| `/close-kiosk`가 `no_process`인데 창이 남음 | v2.8.0 이전 동작. PowerShell 정리로 해결됨 |
| 다른 기기에서 `/shutdown` 403 | 기본 동작. GUI "원격 제어 허용" 체크 |
