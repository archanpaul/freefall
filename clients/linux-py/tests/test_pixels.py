"""Pixel conversion, paste and encoding (port of the pixels.rs tests)."""

from __future__ import annotations

import struct

import pytest
from PIL import Image

from freefall_linux.x11 import pixels as X


def test_bgrx_rows_with_padding_become_rgb():
    # 2x2, BGRX bytes, stride 12 (4 bytes of row padding).
    row = bytes([10, 20, 30, 0, 40, 50, 60, 0]) + b"\xff" * 4
    img = X.to_rgb(row * 2, 2, 2, 12, X.BGRX)
    assert img.getpixel((0, 0)) == (30, 20, 10)
    assert img.getpixel((1, 1)) == (60, 50, 40)
    assert X.x11_stride(2, 32, 32) == 8
    assert X.x11_stride(3, 24, 32) == 12
    with pytest.raises(X.PixelError):
        X.to_rgb(row, 2, 2, 12, X.BGRX)
    with pytest.raises(X.PixelError):
        X.to_rgb(row * 2, 2, 2, 12, X.PixelFormat(32, 0xFF, 0xFF00, 0xFF0000 << 4, True))
    rgb565 = X.to_rgb(struct.pack("<HH", 0xF800, 0x001F), 2, 1, 4, X.PixelFormat(16, 0xF800, 0x07E0, 0x1F, True))
    assert rgb565.getpixel((0, 0))[0] > 240 and rgb565.getpixel((1, 0))[2] > 240


def test_paste_writes_only_inside_the_clip():
    c = X.Canvas.black(4, 4)
    white = Image.new("RGB", (3, 3), (255, 255, 255))
    # A 3x3 window at (1,1), but only its top-left 2x2 is the target's.
    assert c.paste(white, 1, 1, (1, 1, 2, 2)) == 4
    lit = [i for i in range(16) if c.image.getpixel((i % 4, i // 4))[0] == 255]
    assert lit == [5, 6, 9, 10]
    assert c.paste(white, 10, 10, (0, 0, 4, 4)) == 0, "outside the canvas"


def test_downscales_and_encodes_jpeg():
    c = X.Canvas(Image.new("RGB", (8, 4), (200, 0, 0)))
    small = c.fit_width(4)
    assert (small.width, small.height, small.image.getpixel((0, 0))[0]) == (4, 2, 200)
    assert small.jpeg()[:2] == b"\xff\xd8"
    assert X.to_canvas((110.0, 120.0, 50.0, 40.0), (100.0, 100.0, 200.0, 100.0), (400, 200)) == (20, 40, 100, 80)
