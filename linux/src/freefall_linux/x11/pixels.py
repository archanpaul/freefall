"""Pixels with Pillow: X11 ZPixmap rows to RGB, a black canvas that only the
target's windows are pasted on (Private mode), downscaling and JPEG (port of
pixels.rs)."""

from __future__ import annotations

import io
from dataclasses import dataclass

from PIL import Image

MAX_FRAME_WIDTH = 1920  # frames wider than this are scaled down before encoding
JPEG_QUALITY = 70


@dataclass(frozen=True)
class PixelFormat:
    bits_per_pixel: int
    red_mask: int
    green_mask: int
    blue_mask: int
    lsb_first: bool  # image byte order LSBFirst (little endian)


BGRX = PixelFormat(32, 0xFF0000, 0x00FF00, 0x0000FF, True)


class PixelError(RuntimeError):
    pass


def x11_stride(width: int, bits_per_pixel: int, scanline_pad: int) -> int:
    """Bytes per row of a ZPixmap image."""
    bits = width * bits_per_pixel
    pad = scanline_pad or 32
    return (bits + pad - 1) // pad * pad // 8


def _raw_mode(f: PixelFormat) -> str:
    masks = (f.red_mask, f.green_mask, f.blue_mask)
    rgb, bgr = (0xFF0000, 0x00FF00, 0x0000FF), (0x0000FF, 0x00FF00, 0xFF0000)
    if f.bits_per_pixel == 32 and masks in (rgb, bgr):
        # Little endian 0x00RRGGBB is bytes B G R X.
        lsb_bgr = (masks == rgb) == f.lsb_first
        return "BGRX" if lsb_bgr else "XRGB" if masks == rgb else "XBGR"
    if f.bits_per_pixel == 24 and masks in (rgb, bgr):
        return "BGR" if (masks == rgb) == f.lsb_first else "RGB"
    if f.bits_per_pixel == 16 and masks == (0xF800, 0x07E0, 0x001F) and f.lsb_first:
        return "BGR;16"
    raise PixelError(f"unsupported pixel format {f}")


def to_rgb(data: bytes, width: int, height: int, stride: int, f: PixelFormat) -> Image.Image:
    if width <= 0 or height <= 0 or len(data) < stride * height:
        raise PixelError("short image")
    return Image.frombuffer("RGB", (width, height), bytes(data), "raw", _raw_mode(f), stride, 1)


def to_canvas(rect, region, size) -> tuple[int, int, int, int]:
    """A global rect in pixels of a canvas that shows `region` at `size`."""
    sx, sy = size[0] / region[2], size[1] / region[3]

    def r(v: float) -> int:  # Rust's f64::round, half away from zero
        return int(v + 0.5) if v >= 0 else -int(-v + 0.5)

    return (r((rect[0] - region[0]) * sx), r((rect[1] - region[1]) * sy), r(rect[2] * sx), r(rect[3] * sy))


class Canvas:
    def __init__(self, image: Image.Image) -> None:
        self.image = image

    @classmethod
    def black(cls, width: int, height: int) -> Canvas:
        return cls(Image.new("RGB", (width, height)))

    @property
    def width(self) -> int:
        return self.image.width

    @property
    def height(self) -> int:
        return self.image.height

    def paste(self, src: Image.Image, dx: int, dy: int, clip: tuple[int, int, int, int]) -> int:
        """Paste `src` at (dx, dy), writing only inside `clip` and the canvas.
        Returns the number of pixels written."""
        x1 = max(dx, clip[0], 0)
        y1 = max(dy, clip[1], 0)
        x2 = min(dx + src.width, clip[0] + clip[2], self.width)
        y2 = min(dy + src.height, clip[1] + clip[3], self.height)
        if x2 <= x1 or y2 <= y1:
            return 0
        self.image.paste(src.crop((x1 - dx, y1 - dy, x2 - dx, y2 - dy)), (x1, y1))
        return (x2 - x1) * (y2 - y1)

    def fit_width(self, max_w: int = MAX_FRAME_WIDTH) -> Canvas:
        """Box-average down by an integer factor so the width is at most `max_w`."""
        if self.width <= max_w or max_w == 0:
            return self
        k = -(-self.width // max_w)
        return Canvas(self.image.reduce(k))

    def jpeg(self, quality: int = JPEG_QUALITY) -> bytes:
        out = io.BytesIO()
        self.image.save(out, "JPEG", quality=quality)
        return out.getvalue()
