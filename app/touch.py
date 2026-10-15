# -*- coding: utf-8 -*-
"""터치 화면 보조 — 입력 칸을 터치하면 Windows 터치 키보드를 띄우고, 길게 누르면 편집 메뉴를 띄운다.

Tk는 터치를 마우스 클릭으로만 받는다. 그래서 키보드 없는 키오스크에서
  (1) 입력 칸을 눌러도 터치 키보드가 뜨지 않는다 — Windows는 '글자 입력 칸에 초점이 갔다'는 신호를
      받아야 자동으로 띄우는데, Tk의 입력 칸은 직접 그린 창이라 그 신호를 내지 않는다.
  (2) 길게 눌러도 아무 일이 없다 — Windows는 길게 누르기를 오른쪽 클릭으로 바꿔 주는데,
      받아서 띄울 메뉴가 없었다 (붙여넣기를 할 방법이 없다).

터치일 때만 키보드를 띄운다 — 마우스로 누를 때마다 화면 키보드가 올라오면 방해가 된다.
표준 라이브러리(ctypes·tkinter)만 사용한다. 비Windows에서는 아무 일도 하지 않는다.
"""
import ctypes
import logging
import os
import tkinter as tk
import uuid

logger = logging.getLogger(__name__)

# 터치·펜이 만든 마우스 메시지에는 Windows가 이 표식을 붙인다 (GetMessageExtraInfo)
_TOUCH_SIGNATURE_MASK = 0xFFFFFF00
_TOUCH_SIGNATURE = 0xFF515700
_FROM_TOUCH = 0x80                    # 표식이 있고 이 비트가 켜져 있으면 터치, 꺼져 있으면 펜

_CLSID_TIP_INVOCATION = "{4CE576FA-83DC-4F88-951C-9D0782B4E376}"     # UIHostNoLaunch
_IID_TIP_INVOCATION = "{37C994E7-432B-4834-A2F7-DCE1F13B834B}"       # ITipInvocation
_CLSID_INPUT_PANE = "{D5120AA3-46BA-44C5-822D-CA8092C1FC72}"         # FrameworkInputPane
_IID_INPUT_PANE = "{5752238B-24F0-495A-82F1-2FD593056796}"           # IFrameworkInputPane
_CLSCTX_ALL = 0x1 | 0x4 | 0x10

_EDIT_MENU = (("잘라내기", "<<Cut>>"), ("복사", "<<Copy>>"), ("붙여넣기", "<<Paste>>"), ("모두 선택", "<<SelectAll>>"))
_MENU_FONT = ("맑은 고딕", 13)        # 손가락으로 누르기 쉽게 크게


class _Guid(ctypes.Structure):
    _fields_ = [("Data1", ctypes.c_ulong), ("Data2", ctypes.c_ushort),
                ("Data3", ctypes.c_ushort), ("Data4", ctypes.c_ubyte * 8)]


class _Rect(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


def is_touch_message(extra_info):
    """마우스 메시지의 부가 정보(GetMessageExtraInfo 값)가 터치에서 온 것인지."""
    extra_info &= 0xFFFFFFFF
    return (extra_info & _TOUCH_SIGNATURE_MASK) == _TOUCH_SIGNATURE and bool(extra_info & _FROM_TOUCH)


def last_input_was_touch():
    """방금 처리 중인 클릭이 터치에서 온 것인지 (Windows 전용, 그 밖에는 False)."""
    if os.name != "nt":
        return False
    try:
        get_extra = ctypes.windll.user32.GetMessageExtraInfo
        get_extra.restype = ctypes.c_size_t
        return is_touch_message(get_extra())
    except Exception:
        return False


def _guid(text):
    return _Guid.from_buffer_copy(uuid.UUID(text).bytes_le)


def _com_object(clsid, iid):
    """COM 객체 포인터. 호출자가 _release 해야 한다. 만들 수 없으면 None."""
    ole32 = ctypes.OleDLL("ole32")
    try:
        ole32.CoInitialize(None)       # Tk가 이미 초기화했으면 그대로 통과한다
    except OSError:
        pass
    pointer = ctypes.c_void_p()
    try:
        ole32.CoCreateInstance(ctypes.byref(_guid(clsid)), None, _CLSCTX_ALL,
                               ctypes.byref(_guid(iid)), ctypes.byref(pointer))
    except OSError:
        return None
    return pointer if pointer.value else None


def _method(pointer, index, *argtypes):
    """COM 인터페이스의 index번째 메서드 (0~2는 IUnknown)."""
    vtable = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
    return ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)(vtable[index])


def _release(pointer):
    _method(pointer, 2)(pointer)


def keyboard_visible():
    """터치 키보드가 지금 화면에 떠 있는지. 알 수 없으면 None."""
    if os.name != "nt":
        return None
    pane = _com_object(_CLSID_INPUT_PANE, _IID_INPUT_PANE)
    if pane is None:
        return None
    try:
        rect = _Rect()
        if _method(pane, 6, ctypes.POINTER(_Rect))(pane, ctypes.byref(rect)) != 0:      # Location
            return None
        return rect.right > rect.left and rect.bottom > rect.top
    finally:
        _release(pane)


def _toggle_keyboard():
    """터치 키보드 켜기/끄기 전환 (ITipInvocation.Toggle). 성공 여부."""
    tip = _com_object(_CLSID_TIP_INVOCATION, _IID_TIP_INVOCATION)
    if tip is None:
        return False
    try:
        return _method(tip, 3, ctypes.c_void_p)(tip, ctypes.windll.user32.GetDesktopWindow()) == 0
    finally:
        _release(tip)


def show_keyboard():
    """Windows 터치 키보드를 띄운다. 이미 떠 있으면 그대로 둔다. 성공 여부."""
    if os.name != "nt":
        return False
    try:
        if keyboard_visible():
            return True
        if _toggle_keyboard():
            return True
        # 터치 키보드 프로세스가 아직 없으면 띄운 뒤 다시 시도한다
        tabtip = os.path.join(os.environ.get("CommonProgramFiles", r"C:\Program Files\Common Files"),
                              "microsoft shared", "ink", "TabTip.exe")
        if os.path.exists(tabtip):
            os.startfile(tabtip)
            return True
    except Exception as e:
        logger.debug("터치 키보드 표시 실패: %s", e)
    return False


def hide_keyboard():
    """떠 있는 터치 키보드를 내린다."""
    if os.name != "nt":
        return False
    try:
        return bool(keyboard_visible()) and _toggle_keyboard()
    except Exception as e:
        logger.debug("터치 키보드 숨김 실패: %s", e)
        return False


def _editable(widget):
    try:
        return str(widget.cget("state")) == "normal"
    except tk.TclError:
        return False


def _on_tap(event):
    """입력 칸을 터치로 누르면 터치 키보드를 띄운다 (마우스 클릭이면 아무 일도 하지 않는다)."""
    if last_input_was_touch() and _editable(event.widget):
        show_keyboard()


def _on_tap_anywhere(event):
    """입력 칸이 아닌 곳을 터치하면 터치 키보드를 내린다 — 키보드가 저장 버튼 등을 가린 채 남지 않게."""
    if not last_input_was_touch():
        return
    try:
        is_text_widget = event.widget.winfo_class() in ("Entry", "Text")
    except (AttributeError, tk.TclError):       # 메뉴 등 일부는 widget이 문자열로 온다
        return
    if not is_text_widget:
        hide_keyboard()


def _popup_edit_menu(event):
    """오른쪽 클릭(터치로는 길게 누르기) — 잘라내기·복사·붙여넣기·모두 선택 메뉴."""
    widget = event.widget
    editable = _editable(widget)
    try:
        widget.focus_set()
    except tk.TclError:
        return
    menu = tk.Menu(widget, tearoff=0, font=_MENU_FONT)
    for label, virtual_event in _EDIT_MENU:
        changes_text = virtual_event in ("<<Cut>>", "<<Paste>>")
        menu.add_command(
            label=label,
            state="normal" if editable or not changes_text else "disabled",
            command=lambda w=widget, v=virtual_event: w.event_generate(v))
    try:
        menu.tk_popup(event.x_root, event.y_root)
    finally:
        menu.grab_release()


def _select_all(event):
    widget = event.widget
    try:
        if isinstance(widget, tk.Text):
            widget.tag_add("sel", "1.0", "end-1c")
        else:
            widget.select_range(0, "end")
            widget.icursor("end")
    except tk.TclError:
        pass
    return "break"


def install(root):
    """앱의 모든 입력 칸·글상자에 터치 보조를 단다 (위젯마다 따로 달 필요 없이 한 번만 호출).

    customtkinter의 입력 칸·콤보박스·글상자는 안쪽에 tk.Entry / tk.Text를 쓰므로 그 종류 전체에 건다.
    """
    for widget_class in ("Entry", "Text"):
        root.bind_class(widget_class, "<ButtonRelease-1>", _on_tap, add="+")
        root.bind_class(widget_class, "<Button-3>", _popup_edit_menu, add="+")
        root.bind_class(widget_class, "<<SelectAll>>", _select_all)
    root.bind_all("<ButtonRelease-1>", _on_tap_anywhere, add="+")
