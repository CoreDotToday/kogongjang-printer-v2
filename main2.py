import os
import subprocess
import tempfile
import shutil
from typing import Optional
from fastapi import FastAPI, File, UploadFile, BackgroundTasks, Form
from fastapi.middleware.cors import CORSMiddleware
import win32print
import win32ui
from PIL import Image, ImageWin

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

PRINTER_NAME = win32print.GetDefaultPrinter()  # "EPSON L18050 Series"

# ---------- 프린터 관리 함수 ----------

def get_available_printers():
    """설치된 모든 프린터 목록을 반환"""
    printers = []
    printer_enum = win32print.EnumPrinters(win32print.PRINTER_ENUM_LOCAL | win32print.PRINTER_ENUM_CONNECTIONS)
    for printer in printer_enum:
        printers.append({
            "name": printer[2],
            "is_default": printer[2] == win32print.GetDefaultPrinter()
        })
    return printers

# ---------- 핵심 인쇄 함수 ----------


def print_without_margins(path: str, printer: str = PRINTER_NAME):
    if not os.path.exists(path):
        raise FileNotFoundError(path)
    
    # 이미지 열기
    image = Image.open(path)
    
    # 프린터 DC 생성
    hdc = win32ui.CreateDC()
    hdc.CreatePrinterDC(printer)
    
    # 프린터의 실제 인쇄 가능 영역 가져오기
    printable_area = hdc.GetDeviceCaps(110), hdc.GetDeviceCaps(111)  # PHYSICALWIDTH, PHYSICALHEIGHT
    printer_size = hdc.GetDeviceCaps(110), hdc.GetDeviceCaps(111)
    printer_margins = (
        hdc.GetDeviceCaps(112),  # PHYSICALOFFSETX
        hdc.GetDeviceCaps(113)   # PHYSICALOFFSETY
    )
    
    # 이미지 크기 조정 (프린터 해상도에 맞춤)
    printer_dpi = (hdc.GetDeviceCaps(88), hdc.GetDeviceCaps(90))  # LOGPIXELSX, LOGPIXELSY
    
    # 인쇄 시작
    hdc.StartDoc(path)
    hdc.StartPage()
    
    # 여백 없이 전체 영역에 이미지 그리기
    dib = ImageWin.Dib(image)
    # 여백을 제거하기 위해 음수 오프셋 사용
    dib.draw(hdc.GetHandleOutput(), (-printer_margins[0], -printer_margins[1], 
                                      printable_area[0] - printer_margins[0], 
                                      printable_area[1] - printer_margins[1]))
    
    # 인쇄 종료
    hdc.EndPage()
    hdc.EndDoc()
    hdc.DeleteDC()

def print_with_mspaint(path: str, printer: str = PRINTER_NAME):
    if not os.path.exists(path):
        raise FileNotFoundError(path)
    # MSPaint는 /pt (print-to) 옵션을 지원한다.  종료까지 블록되므로 & 백그라운드 실행 권장
    cmd = f'mspaint /pt "{path}" "{printer}"'
    completed = subprocess.run(cmd, shell=True)
    if completed.returncode != 0:
        raise RuntimeError(f"MSPaint 인쇄 실패: rc={completed.returncode}")

# ---------- FastAPI 엔드포인트 ----------


@app.get("/printers")
async def list_printers():
    """설치된 프린터 목록 조회"""
    try:
        printers = get_available_printers()
        default_printer = win32print.GetDefaultPrinter()
        return {
            "printers": printers,
            "default": default_printer,
            "count": len(printers)
        }
    except Exception as e:
        return {"error": str(e), "printers": [], "default": None}


@app.post("/print-image")
async def print_image(
    file: UploadFile = File(...),
    printer: Optional[str] = Form(None),
    tasks: BackgroundTasks = BackgroundTasks(),
):
    """
    이미지를 지정된 프린터로 인쇄 (여백 없이)

    Args:
        file: 인쇄할 이미지 파일
        printer: 프린터 이름 (선택사항, 없으면 기본 프린터 사용)
    """
    # 확장자 보존
    suffix = os.path.splitext(file.filename)[1] or ".png"
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        shutil.copyfileobj(file.file, tmp)
        tmp_path = tmp.name

    # 프린터 이름이 없으면 기본 프린터 사용
    target_printer = printer if printer else PRINTER_NAME

    # 백그라운드에서 인쇄 + 일정시간 뒤 임시파일 삭제 (여백 없는 인쇄 사용)
    tasks.add_task(print_without_margins, tmp_path, target_printer)
    tasks.add_task(lambda p=tmp_path: os.remove(p))
    return {
        "status": "queued",
        "file": file.filename,
        "printer": target_printer
    }
