# -*- coding: utf-8 -*-
"""
프린터 서버 Release 버전 빌드 스크립트
Nuitka를 사용하여 단일 실행 파일(.exe) 생성
Python 설치 없이 어떤 Windows에서든 실행 가능
"""
import subprocess
import sys
import os
import shutil

SPLASH_PATH = os.path.join("dist", "splash.png")


def make_splash(version):
    """onefile 압축 해제 동안 보여줄 스플래시 이미지 생성 (PIL + 번들 나눔 폰트).

    "더블클릭했는데 아무것도 안 뜸" 오해를 막는 것이 목적. 생성 실패 시 None (스플래시 없이 빌드).
    """
    try:
        from PIL import Image, ImageDraw, ImageFont
        font_path = os.path.join("assets", "fonts", "nanum.ttf")
        w, h = 460, 200
        img = Image.new("RGB", (w, h), (28, 30, 36))
        draw = ImageDraw.Draw(img)
        draw.rectangle([0, 0, w - 1, h - 1], outline=(70, 110, 190), width=3)
        title = ImageFont.truetype(font_path, 26)
        body = ImageFont.truetype(font_path, 16)
        small = ImageFont.truetype(font_path, 13)
        draw.text((30, 44), "코어닷투데이 프린터 서버", font=title, fill=(235, 235, 240))
        draw.text((30, 96), "시작하는 중입니다… 잠시만 기다려 주세요.", font=body, fill=(180, 190, 210))
        draw.text((30, 124), "처음 실행은 파일을 준비하느라 더 걸릴 수 있습니다.", font=small, fill=(130, 140, 160))
        draw.text((30, 160), f"v{version}", font=small, fill=(90, 150, 255))
        os.makedirs(os.path.dirname(SPLASH_PATH), exist_ok=True)
        img.save(SPLASH_PATH, "PNG")
        return SPLASH_PATH
    except Exception as e:
        print(f"[경고] 스플래시 이미지 생성 실패 ({e}) — 스플래시 없이 빌드합니다.")
        return None


def check_nuitka():
    """Nuitka 설치 확인 및 자동 설치"""
    try:
        import nuitka
        print("[OK] Nuitka가 이미 설치되어 있습니다.")
        return True
    except ImportError:
        print("Nuitka가 설치되어 있지 않습니다.")
        print("Nuitka를 설치합니다...")
        subprocess.check_call([sys.executable, "-m", "pip", "install", "nuitka", "ordered-set"])
        print("[OK] Nuitka 설치 완료")
        return True


def build_exe():
    """실행 파일 빌드"""
    print("\n" + "=" * 60)
    print("프린터 서버 Release 빌드 시작 (Nuitka 단일 파일 버전)")
    print("=" * 60 + "\n")

    script_dir = os.path.dirname(os.path.abspath(__file__))
    os.chdir(script_dir)

    print(f"작업 디렉토리: {script_dir}\n")

    if not check_nuitka():
        print("[ERROR] Nuitka 설치 실패")
        return False

    # 아이콘 파일 확인
    icon_file = "printer.ico"
    has_icon = os.path.exists(icon_file)
    if not has_icon:
        print(f"[경고] {icon_file} 파일이 없습니다. 기본 아이콘을 사용합니다.")

    from app import VERSION
    version4 = ".".join((VERSION.split(".") + ["0", "0", "0"])[:4])   # 2.9.0 → 2.9.0.0 (Windows 버전 리소스)
    splash = make_splash(VERSION)

    # 이전 빌드 잔여물 정리 (Nuitka가 예상 밖 파일을 빌드 산출물로 오인하지 않도록)
    for leftover in ("_nuitka_temp.exe", "_nuitka_temp.pdb"):
        leftover_path = os.path.join("dist", leftover)
        if os.path.exists(leftover_path):
            os.remove(leftover_path)
            print(f"[정리] 이전 빌드 잔여물 삭제: {leftover_path}")

    # Nuitka 빌드 명령어 구성
    # 주의: --zig는 사용하지 않는다 — zig cc가 Windows 링킹 시 .pdb를 생성해
    # Nuitka onefile 빌드가 "unwanted .pdb file" FATAL로 실패한다 (Nuitka 4.x + zig 0.16 조합).
    # MSVC(설치 시) 또는 MinGW64(자동 다운로드·캐시)가 대신 사용된다.
    cmd = [
        sys.executable, "-m", "nuitka",
        "--mode=onefile",
        # attach: 더블클릭이면 콘솔 없음, cmd에서 실행하면 그 창에 stdout/stderr가 붙는다 (현장 진단용)
        "--windows-console-mode=attach",
        # 압축 해제 폴더를 고정 — 한 번만 풀고 재사용(두 번째 실행부터 즉시 기동),
        # %TEMP% 정리 정책·AppLocker의 TEMP 실행 차단 영향 축소, 폴더를 열어 상태 확인 가능
        "--onefile-tempdir-spec={CACHE_DIR}\\CoreDotPrinter\\{VERSION}",
        # Windows 버전 리소스 (exe 속성에 표시, {VERSION} 치환에도 사용)
        "--company-name=CoreDot Today",
        "--product-name=CoreDotPrinter",
        f"--product-version={version4}",
        f"--file-version={version4}",
        "--file-description=CoreDot Today Printer API Server",
        # CI 등 비대화형 환경에서 Dependency Walker·MinGW 자동 다운로드 프롬프트에 멈추지 않도록
        "--assume-yes-for-downloads",
        "--output-filename=프린터서버.exe",
        "--output-dir=dist",
        # 패키지 포함
        "--include-package=fastapi",
        "--include-package=starlette",
        "--include-package=uvicorn",
        "--include-package=pydantic",
        "--include-package=pydantic_core",
        "--include-package=annotated_types",
        "--include-package=PIL",
        "--include-package=anyio",
        "--include-package=h11",
        "--include-package=click",
        "--include-package=python_multipart",
        "--include-module=win32print",
        "--include-module=win32ui",
        "--include-module=win32crypt",   # DPAPI — 빠지면 토큰 · 연결 키가 조용히 평문으로 남는다 (다시 점검의 보안 리뷰)
        "--include-module=pywintypes",
        "--include-module=pythoncom",    # 방화벽 상태 · 키오스크 크롬 찾기를 COM 으로 — PowerShell 을 띄우지 않는다 (2026-10-24)
        "--include-package=win32com",
        "--include-package=app",
        "--include-package=qrcode",
        # PDF 인쇄 (app/pdfpages.py, 2026-11-10) — pdfium.dll · version.json 은 Nuitka 의 pypdfium2 설정이 함께 싣는다
        "--include-package=pypdfium2",
        "--include-package=pypdfium2_raw",
        "--include-package=pypdfium2_cfg",
        # 번들 자산 (템플릿·배경·폰트)
        "--include-data-dir=assets=assets",
        "--include-package=customtkinter",
        "--include-package-data=customtkinter",
        # tkinter 플러그인
        "--enable-plugin=tk-inter",
        # 빌드 후 중간 파일 정리
        "--remove-output",
    ]

    # 스플래시 (onefile 압축 해제 동안 표시, 창 생성 시 app.diag가 내림)
    if splash:
        cmd.append(f"--onefile-windows-splash-screen-image={splash}")
        print(f"[OK] 스플래시: {splash}")

    # 아이콘 추가
    if has_icon:
        cmd.append(f"--windows-icon-from-ico={icon_file}")
        cmd.append(f"--include-data-file={icon_file}={icon_file}")
        print(f"[OK] 아이콘: {icon_file}")

    # 메인 스크립트
    cmd.append("printer_server.py")

    print("\n빌드 명령어:")
    print(" ".join(cmd[:8]) + " ... (옵션 생략)")
    print("\n빌드 중... (첫 빌드는 수 분 소요될 수 있습니다)\n")

    try:
        subprocess.run(cmd, check=True)
    except subprocess.CalledProcessError as e:
        print(f"\n[ERROR] 빌드 중 오류 발생: {e}")
        return False
    except Exception as e:
        print(f"\n[ERROR] 예상치 못한 오류: {e}")
        return False

    print("\n" + "=" * 60)
    print("[SUCCESS] 빌드 성공!")
    print("=" * 60)

    exe_path = os.path.join(script_dir, "dist", "프린터서버.exe")

    if os.path.exists(exe_path):
        size_mb = os.path.getsize(exe_path) / 1024 / 1024
        print(f"\n실행 파일 위치: {exe_path}")
        print(f"파일 크기: {size_mb:.2f} MB")

        # Release 폴더 생성 — 옛 파일은 지운다. 시험 삼아 띄운 exe 가 옆에 config.json(중앙제어 토큰 포함)·
        # 로그를 남기므로, 그대로 두면 release 폴더째 다른 PC 로 옮길 때 이 PC 의 토큰이 따라간다
        release_dir = os.path.join(script_dir, "release")
        if os.path.isdir(release_dir):
            for name in os.listdir(release_dir):
                target = os.path.join(release_dir, name)
                if os.path.isfile(target):
                    os.remove(target)
        os.makedirs(release_dir, exist_ok=True)

        release_exe = os.path.join(release_dir, "프린터서버.exe")
        shutil.copy2(exe_path, release_exe)
        print(f"\n[OK] Release 폴더에 복사됨: {release_exe}")

        # GitHub 릴리스 자산용 ASCII 파일명 사본
        # (한글 자산명은 GitHub이 'default.exe'로 바꿔버리므로 ASCII 이름이 필요)
        release_tag = VERSION   # 태그·자산 이름은 판 번호 그대로 (2.10.3 부터 — 앞 두 자리면 2.10.x 를 이어 올릴 수 없다)
        asset_exe = os.path.join(release_dir, f"CoreDotPrinter-{release_tag}.exe")
        shutil.copy2(exe_path, asset_exe)
        print(f"[OK] 릴리스 자산 사본 생성됨: {asset_exe}")
        print("     GitHub 게시는 WSL에서 scripts/publish_release.sh 실행")

        readme_path = os.path.join(release_dir, "README.txt")
        with open(readme_path, "w", encoding="utf-8") as f:
            f.write("프린터 서버 - 단일 실행 파일 버전\n")
            f.write("=" * 50 + "\n\n")
            f.write("특징:\n")
            f.write("- Python 설치 불필요\n")
            f.write("- 단일 exe 파일로 실행\n")
            f.write("- 어떤 Windows PC에서든 실행 가능\n\n")
            f.write("실행 방법:\n")
            f.write("1. '프린터서버.exe'를 더블클릭하여 실행 (설정·로그는 %LOCALAPPDATA%\\CoreDotPrinter 에 — exe 옆엔 남지 않습니다)\n")
            f.write("2. GUI에서 프린터 선택\n")
            f.write("3. '시작' 버튼 클릭 (기본 포트 8000)\n\n")
            f.write("중앙제어 (여러 PC 의 프린터를 중앙 한 곳에서):\n")
            f.write("- '중앙제어' 탭 -> '중앙제어 사용' 체크. 주소를 비우면 같은 네트워크의 중앙을 스스로 찾습니다\n")
            f.write("- 붙기: '연결 키' 에 중앙 대시보드 설정 탭의 숫자 4자리를 넣거나, 화면에 뜬 4자리 연결 번호를\n")
            f.write("  중앙 대시보드의 '키오스크 PC' 에서 칩니다 (한 번만)\n")
            f.write("- 프린터 위치: 프린터가 이 PC 에 있으면 '이 PC 에', 중앙 PC 에 있으면 '중앙 PC 에'(넘기기만)\n")
            f.write("- 이 PC 에서 중앙도 켜려면 '이 PC 를 중앙으로' (중앙은 포트 8100 — 이 프로그램의 8000 과 겹치지 않습니다).\n")
            f.write("  중앙의 파일 · 데이터는 exe 옆 '중앙제어' 폴더 하나에 생깁니다. 인터넷이 안 되면 central.exe 를 그 폴더에 두세요\n\n")
            f.write("API 엔드포인트 (자세한 것은 /docs):\n")
            f.write("- GET  /printers        : 프린터 목록·용도별 줄\n")
            f.write("- POST /print-image     : 이미지 인쇄 (printer=별칭, 중앙제어면 kind/name/ref 와 함께 중앙으로)\n")
            f.write("- GET  /print-jobs/{id} : 인쇄 작업 상태 (central-<번호> 는 중앙의 작업)\n")
            f.write("- GET  /health          : 서버 상태 확인\n")
        print("[OK] README.txt 생성됨")

        print("\n" + "=" * 60)
        print(f"Release 폴더: {release_dir}")
        print("=" * 60)
        print("\n[INFO] 배포 준비 완료!")
        print("프린터서버.exe 파일 하나만 배포하면 됩니다.\n")

    return True


if __name__ == "__main__":
    print("=" * 60)
    print("    프린터 서버 Release 빌드 도구 (Nuitka)")
    print("=" * 60)

    success = build_exe()

    if success:
        print("\n[SUCCESS] 모든 작업이 완료되었습니다!")
        print("\n사용 방법:")
        print("1. release 폴더로 이동")
        print("2. '프린터서버.exe' 더블클릭 (Python 설치 불필요)")
    else:
        print("\n[ERROR] 빌드 실패")
        sys.exit(1)

    input("\n\n계속하려면 Enter를 누르세요...")
