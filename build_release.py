# -*- coding: utf-8 -*-
"""
코끼리공장 프린터 (Kogongjang Printer) Release 빌드 스크립트
Nuitka를 사용하여 단일 실행 파일(.exe) 생성
Python 설치 없이 어떤 Windows에서든 실행 가능
"""
import subprocess
import sys
import os
import shutil

SPLASH_PATH = os.path.join("dist", "splash.png")
#: dist 에 만드는 exe · 릴리스 자산 이름 (ASCII — 한글 자산명은 GitHub 이 'default.exe' 로 바꾼다)
EXE_NAME = "KogongjangPrinter.exe"
ASSET_PREFIX = "KogongjangPrinter"
#: 1.0.1 까지의 자산 이름 — 이미 깔린 0.0.9 ~ 1.0.1 은 이 이름만 찾는다. CI 가 같은 exe 를 이 이름으로도 붙인다
LEGACY_ASSET_PREFIX = "CoreDotPrinter"


#: 시작 화면 · 앱 화면이 같이 쓰는 아이마음 관리자 화면 색 (app/theme.py 와 같은 값)
SPLASH_SKY = (0x99, 0xD6, 0xEA)
SPLASH_PURPLE = (0x7D, 0x55, 0xC7)
SPLASH_ORANGE = (0xFF, 0x9E, 0x1B)
SPLASH_INK = (0x1F, 0x23, 0x28)
SPLASH_MUTE = (0x5B, 0x64, 0x70)
SPLASH_LINE = (0xDC, 0xD3, 0xEE)


def _splash_fonts():
    """(보통, 굵게) 글꼴 파일 — 윈도우의 맑은 고딕, 없으면(빌드 PC 에 없을 때) 저장소의 나눔 글꼴."""
    windir = os.environ.get("WINDIR", r"C:\Windows")
    regular, bold = os.path.join(windir, "Fonts", "malgun.ttf"), os.path.join(windir, "Fonts", "malgunbd.ttf")
    nanum = os.path.join("assets", "fonts", "nanum.ttf")
    if os.path.isfile(regular):
        return regular, (bold if os.path.isfile(bold) else regular)
    return nanum, nanum


def make_splash(version, path=None):
    """onefile 압축 해제 동안 보여줄 시작 화면 그림 — 하늘색 바탕에 흰 카드 (아이마음 관리자 화면과 같은 색 · 맑은 고딕).

    "더블클릭했는데 아무것도 안 뜸" 오해를 막는 것이 목적. 생성 실패 시 None (시작 화면 없이 빌드).
    """
    path = path or SPLASH_PATH
    try:
        from PIL import Image, ImageDraw, ImageFont
        regular, bold = _splash_fonts()
        scale = 2   # 크게 그려 줄인다 — 둥근 모서리 · 글자 가장자리가 매끈하게
        w, h = 480, 220
        img = Image.new("RGB", (w * scale, h * scale), SPLASH_SKY)
        draw = ImageDraw.Draw(img)

        def px(*values):
            return [v * scale for v in values]

        def font(file, size):
            return ImageFont.truetype(file, size * scale)

        draw.rounded_rectangle(px(16, 16, w - 16, h - 16), radius=22 * scale, fill=(255, 255, 255),
                               outline=SPLASH_LINE, width=scale)
        title, sub, body, small, pill = font(bold, 26), font(regular, 12), font(regular, 15), font(regular, 12), font(bold, 13)
        draw.text(px(40, 40), "코끼리공장 프린터", font=title, fill=SPLASH_PURPLE)
        draw.text(px(42, 78), "Kogongjang Printer", font=sub, fill=SPLASH_MUTE)
        tag = f"v{version}"
        tw = draw.textlength(tag, font=pill) / scale
        draw.rounded_rectangle(px(w - 40 - tw - 24, 42, w - 40, 68), radius=13 * scale, fill=SPLASH_ORANGE)
        draw.text(px(w - 40 - tw - 12, 46), tag, font=pill, fill=(255, 255, 255))
        draw.line(px(40, 110, w - 40, 110), fill=SPLASH_LINE, width=scale)
        draw.text(px(40, 126), "시작하는 중입니다. 잠시만 기다려 주세요.", font=body, fill=SPLASH_INK)
        draw.text(px(40, 154), "처음 실행은 파일을 준비하느라 더 걸릴 수 있습니다.", font=small, fill=SPLASH_MUTE)
        img = img.resize((w, h), Image.LANCZOS)
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        img.save(path, "PNG")
        return path
    except Exception as e:
        print(f"[경고] 시작 화면 그림 생성 실패 ({e}) — 시작 화면 없이 빌드합니다.")
        return None


def release_notes(version):
    """릴리스 설명 — app/changelog.py 의 그 판 내용. 그 판이 없으면 None (CI 는 태그 메시지로 대신한다)."""
    from app.changelog import CHANGELOG
    for ver, date, changes in CHANGELOG:
        if ver == version:
            lines = [f"코끼리공장 프린터 {version} ({date})", ""]
            lines += [f"- {change}" for change in changes]
            lines += ["", f"- 받을 파일: {ASSET_PREFIX}-{version}.exe. {LEGACY_ASSET_PREFIX}-{version}.exe 는 같은 파일로, "
                          "1.0.1 이하가 자동 업데이트로 받는 이름입니다."]
            return "\n".join(lines) + "\n"
    return None


def write_release_notes(version, path):
    """release_notes 를 파일로 (CI 의 릴리스 설명). 그 판이 changelog 에 없으면 쓰지 않고 False."""
    notes = release_notes(version)
    if notes is None:
        return False
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(notes)
    return True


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
    print("코끼리공장 프린터 Release 빌드 시작 (Nuitka 단일 파일 버전)")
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
        # 1.0.2 부터 KogongjangPrinter (1.0.1 까지 CoreDotPrinter — 원래 코어닷프린터와 같은 폴더였다)
        "--onefile-tempdir-spec={CACHE_DIR}\\KogongjangPrinter\\{VERSION}",
        # Windows 버전 리소스 (exe 속성에 표시, {VERSION} 치환에도 사용)
        "--company-name=Kogongjang",
        "--product-name=Kogongjang Printer",
        f"--product-version={version4}",
        f"--file-version={version4}",
        "--file-description=Kogongjang Printer",
        # CI 등 비대화형 환경에서 Dependency Walker·MinGW 자동 다운로드 프롬프트에 멈추지 않도록
        "--assume-yes-for-downloads",
        f"--output-filename={EXE_NAME}",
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
        # 1.0.4 — exe 를 가볍게: win32com 의 시험 · 예제 · 서버 예시는 쓰지 않는다 (--include-package 보다 앞선다).
        # 빼면 안 되는 것을 뺐는지는 CI 의 '빌드한 exe 켜 보기' 가 윈도우에서 직접 본다
        "--nofollow-import-to=win32com.test",
        "--nofollow-import-to=win32com.demos",
        "--nofollow-import-to=win32com.servers",
        "--nofollow-import-to=uvicorn.protocols.websockets",
        "--nofollow-import-to=uvicorn.loops.uvloop",
        "--nofollow-import-to=uvicorn.protocols.http.httptools_impl",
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

    exe_path = os.path.join(script_dir, "dist", EXE_NAME)

    if os.path.exists(exe_path):
        size_mb = os.path.getsize(exe_path) / 1024 / 1024
        print(f"\n실행 파일 위치: {exe_path}")
        print(f"파일 크기: {size_mb:.2f} MB")

        # Release 폴더 생성 — 옛 파일은 지운다. 시험 삼아 띄운 exe 가 옆에 config.json · 로그를 남기므로,
        # 그대로 두면 release 폴더째 다른 PC 로 옮길 때 이 PC 의 설정이 따라간다
        release_dir = os.path.join(script_dir, "release")
        if os.path.isdir(release_dir):
            for name in os.listdir(release_dir):
                target = os.path.join(release_dir, name)
                if os.path.isfile(target):
                    os.remove(target)
        os.makedirs(release_dir, exist_ok=True)

        # GitHub 릴리스 자산 — ASCII 이름 (한글 자산명은 GitHub이 'default.exe'로 바꿔버린다). 태그 · 자산 이름은 판 번호 그대로
        release_tag = VERSION
        asset_exe = os.path.join(release_dir, f"{ASSET_PREFIX}-{release_tag}.exe")
        shutil.copy2(exe_path, asset_exe)
        print(f"\n[OK] 릴리스 자산 생성됨: {asset_exe}")
        print("     GitHub 게시는 v<판> 태그를 올리면 CI 가 한다 (.github/workflows/ci.yml — 옛 이름 사본도 함께 붙인다)")

        readme_path = os.path.join(release_dir, "README.txt")
        with open(readme_path, "w", encoding="utf-8") as f:
            f.write("코끼리공장 프린터 (Kogongjang Printer) - 단일 실행 파일 버전\n")
            f.write("=" * 50 + "\n\n")
            f.write("특징:\n")
            f.write("- Python 설치 불필요\n")
            f.write("- 단일 exe 파일로 실행\n")
            f.write("- 어떤 Windows PC에서든 실행 가능\n\n")
            f.write("실행 방법:\n")
            f.write(f"1. '{ASSET_PREFIX}-{release_tag}.exe'를 더블클릭하여 실행 (설정·로그는 %LOCALAPPDATA%\\KogongjangPrinter 에 — exe 옆엔 남지 않습니다)\n")
            f.write("2. GUI에서 프린터 선택\n")
            f.write("3. '시작' 버튼 클릭 (기본 포트 8000)\n\n")
            f.write("API 엔드포인트 (자세한 것은 /docs):\n")
            f.write("- GET  /printers        : 프린터 목록·용도별 줄\n")
            f.write("- POST /print-image     : 이미지 인쇄 (printer=별칭, 용지 크기·job_key 등)\n")
            f.write("- GET  /print-jobs/{id} : 인쇄 작업 상태\n")
            f.write("- GET  /health          : 서버 상태 확인\n")
        print("[OK] README.txt 생성됨")

        print("\n" + "=" * 60)
        print(f"Release 폴더: {release_dir}")
        print("=" * 60)
        print("\n[INFO] 배포 준비 완료!")
        print(f"{ASSET_PREFIX}-{release_tag}.exe 파일 하나만 배포하면 됩니다.\n")

    return True


if __name__ == "__main__":
    print("=" * 60)
    print("    코끼리공장 프린터 Release 빌드 도구 (Nuitka)")
    print("=" * 60)

    success = build_exe()

    if success:
        print("\n[SUCCESS] 모든 작업이 완료되었습니다!")
        print("\n사용 방법:")
        print("1. release 폴더로 이동")
        print(f"2. '{ASSET_PREFIX}-<판>.exe' 더블클릭 (Python 설치 불필요)")
    else:
        print("\n[ERROR] 빌드 실패")
        sys.exit(1)

    input("\n\n계속하려면 Enter를 누르세요...")
