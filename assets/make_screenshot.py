"""Capture a screenshot of one tool page (dev-only, requires Pillow).

Run from the repo root:
    python assets/make_screenshot.py space_analyzer dark-space-analyzer.png

The app window opens briefly, the named tool is shown, the client area is
captured, and the window closes. Drives and the elevation chip are staged
with dummy values, so no real machine data ends up in the image. Captures
whatever theme is currently saved, so switch the app's theme first if you
want the other one.
"""

import ctypes
import os
import sys
import time
from unittest.mock import patch

from PIL import Image

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from power_tool.core import admin  # noqa: E402
from power_tool.main import PowerToolApp  # noqa: E402
from power_tool.tools import disk_cleanup  # noqa: E402

DUMMY_DRIVES = [
    {"drive": "C:", "label": "System", "total": 549755813888,
     "free": 137438953472, "filesystem": "NTFS", "type": 3},
    {"drive": "D:", "label": "Data", "total": 2199023255552,
     "free": 1610612736000, "filesystem": "NTFS", "type": 3},
]

PW_RENDERFULLCONTENT = 2
SCREENSHOTS = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                          "screenshots")


class _RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32),
        ("biHeight", ctypes.c_int32), ("biPlanes", ctypes.c_uint16),
        ("biBitCount", ctypes.c_uint16), ("biCompression", ctypes.c_uint32),
        ("biSizeImage", ctypes.c_uint32), ("biXPelsPerMeter", ctypes.c_int32),
        ("biYPelsPerMeter", ctypes.c_int32), ("biClrUsed", ctypes.c_uint32),
        ("biClrImportant", ctypes.c_uint32),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER),
                ("bmiColors", ctypes.c_uint32 * 3)]


def _enable_dpi_awareness() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except (AttributeError, OSError):
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except (AttributeError, OSError):
            pass


def _capture_client(hwnd: int) -> Image.Image:
    user32, gdi32 = ctypes.windll.user32, ctypes.windll.gdi32
    user32.GetWindowDC.restype = ctypes.c_void_p
    user32.GetWindowDC.argtypes = [ctypes.c_void_p]
    user32.GetWindowRect.argtypes = [ctypes.c_void_p,
                                    ctypes.POINTER(_RECT)]
    user32.GetClientRect.argtypes = [ctypes.c_void_p,
                                    ctypes.POINTER(_RECT)]
    user32.PrintWindow.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                  ctypes.c_uint]
    user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    gdi32.CreateCompatibleDC.restype = ctypes.c_void_p
    gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
    gdi32.CreateCompatibleBitmap.restype = ctypes.c_void_p
    gdi32.CreateCompatibleBitmap.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                            ctypes.c_int]
    gdi32.SelectObject.restype = ctypes.c_void_p
    gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
    gdi32.DeleteDC.argtypes = [ctypes.c_void_p]
    gdi32.GetDIBits.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                               ctypes.c_uint, ctypes.c_uint, ctypes.c_void_p,
                               ctypes.POINTER(_BITMAPINFO), ctypes.c_uint]

    window = _RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(window))
    width, height = window.right - window.left, window.bottom - window.top
    client = _RECT()
    user32.GetClientRect(hwnd, ctypes.byref(client))
    client_w, client_h = client.right, client.bottom

    hdc = user32.GetWindowDC(hwnd)
    mem = gdi32.CreateCompatibleDC(hdc)
    bitmap = gdi32.CreateCompatibleBitmap(hdc, width, height)
    old = gdi32.SelectObject(mem, bitmap)
    try:
        user32.PrintWindow(hwnd, mem, PW_RENDERFULLCONTENT)
        info = _BITMAPINFO()
        info.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        info.bmiHeader.biWidth = width
        info.bmiHeader.biHeight = -height  # top-down
        info.bmiHeader.biPlanes = 1
        info.bmiHeader.biBitCount = 32
        buffer = ctypes.create_string_buffer(width * height * 4)
        gdi32.GetDIBits(mem, bitmap, 0, height, buffer,
                       ctypes.byref(info), 0)
    finally:
        gdi32.SelectObject(mem, old)
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(mem)
        user32.ReleaseDC(hwnd, hdc)

    image = Image.frombuffer("RGB", (width, height), buffer,
                            "raw", "BGRX", 0, 1)
    border = (width - client_w) // 2
    top = height - client_h - border
    return image.crop((border, top, border + client_w, top + client_h))


def main() -> None:
    tool = sys.argv[1] if len(sys.argv) > 1 else "space_analyzer"
    name = sys.argv[2] if len(sys.argv) > 2 else f"dark-{tool.replace('_', '-')}.png"
    _enable_dpi_awareness()
    with patch.object(disk_cleanup, "gather", return_value=DUMMY_DRIVES), \
            patch.object(admin, "is_admin", return_value=True):
        app = PowerToolApp()
        try:
            app.show_tool(f"power_tool.tools.{tool}")
            deadline = time.monotonic() + 2.0  # let the drive query land
            while time.monotonic() < deadline:
                app.update()
                time.sleep(0.05)
            user32 = ctypes.windll.user32
            user32.FindWindowW.restype = ctypes.c_void_p
            hwnd = user32.FindWindowW(None, app.title())
            if not hwnd:
                raise SystemExit("could not find the app window")
            image = _capture_client(hwnd)
            os.makedirs(SCREENSHOTS, exist_ok=True)
            path = os.path.join(SCREENSHOTS, name)
            image.save(path)
            print(f"Wrote {path} ({image.width}x{image.height})")
        finally:
            app.destroy()


if __name__ == "__main__":
    main()
