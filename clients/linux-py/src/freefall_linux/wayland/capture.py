"""`Capture` over a portal stream (port of PortalCapture in portal_dbus.rs).

Every capture cycle takes one fresh frame in `refresh` and answers bounds,
windows and pixels from that same frame, so a window resized in between never
mixes two sizes."""

from __future__ import annotations

import io

from PIL import Image

from .. import protocol as P
from ..backend import Frame
from ..privacy import CapturePlan, Rect, TargetBinding, WindowInfo
from ..x11 import pixels
from .portal import IRect, Placement, PortalError, Stream, placements


def visible_part(image: Image.Image) -> IRect | None:
    """The window inside a window stream: the box of its opaque pixels. The
    rest is the shadow and the padding up to the monitor's size. A window that
    is translucent all over falls back to everything drawn."""
    if "A" not in image.getbands():
        return (0, 0, image.width, image.height)
    alpha = image.getchannel("A")
    box = alpha.point([0] * 255 + [255]).getbbox() or alpha.getbbox()
    return (box[0], box[1], box[2] - box[0], box[3] - box[1]) if box else None


class PortalCapture:
    def __init__(self, stream: Stream, frames, target: TargetBinding | None) -> None:
        self.stream = stream
        self.frames = frames
        self.target = target  # Private mode: the app the user picked the window for
        self.image: Image.Image | None = None
        self.visible: IRect | None = None
        self.size: tuple[int, int] | None = None  # of the last frame, kept when there is none now
        self.mismatch: str | None = None  # why the app's elements have no positions

    def refresh(self) -> None:
        self.image = self.visible = None
        png = self.frames.fresh()
        if png is None:
            return
        image = Image.open(io.BytesIO(png))
        image.load()
        self.size = image.size
        if self.target is not None:
            self.visible = visible_part(image)
        self.image = image

    def _bounds(self) -> Rect | None:
        if self.target is not None or self.stream.size is None:
            # A window stream is its own display, measured in its pixels.
            w, h = self.size or (0, 0)
            x, y = (0, 0) if self.target is not None else self.stream.position or (0, 0)
        else:
            (w, h), (x, y) = self.stream.size, self.stream.position or (0, 0)
        return (float(x), float(y), float(w), float(h)) if w > 0 and h > 0 else None

    def displays(self) -> list[dict]:
        b = self._bounds()
        if b is None or self.size is None:
            return []
        return [P.display_info(1, b[2], b[3], self.size[0] / b[2], (b[0], b[1]))]

    def display_bounds(self, display: int) -> Rect | None:
        return self._bounds() if display == 1 else None

    def windows(self) -> list[WindowInfo]:
        """Private mode: the one window the user picked. Wayland does not say
        which process owns it; the binding is the user's pick."""
        if self.target is None or self.visible is None:
            return []
        return [WindowInfo(self.target, tuple(float(v) for v in self.visible), True)]

    def grab(self, display: int, plan: CapturePlan) -> Frame:
        bounds = self._bounds()
        if display != 1 or bounds is None or self.image is None:
            raise PortalError("no frame from the compositor")
        if (plan.keep is not None) != (self.target is not None):
            raise PortalError("the stream does not match the capture scope")
        full = (0, 0, *self.image.size)
        region = pixels.to_canvas(plan.region, bounds, self.image.size)
        canvas = pixels.Canvas.black(max(1, region[2]), max(1, region[3]))
        rgb = self.image.convert("RGB")
        for keep in [full] if plan.keep is None else [pixels.to_canvas(k, bounds, self.image.size) for k in plan.keep]:
            clip = (keep[0] - region[0], keep[1] - region[1], keep[2], keep[3])
            canvas.paste(rgb, -region[0], -region[1], clip)
        canvas = canvas.fit_width(pixels.MAX_FRAME_WIDTH)
        return Frame(canvas.jpeg(pixels.JPEG_QUALITY), canvas.width, canvas.height, self.target)

    def place(self, windows: list[IRect | None]) -> list[Placement | None]:
        """For the accessibility walk: where the target's windows sit in the
        frame of this cycle."""
        placed = placements(windows, self.visible, self.size)
        self.mismatch = None
        if self.visible is not None and not any(placed):
            sizes = ", ".join(f"{w[2]}x{w[3]}" for w in windows if w is not None) or "none"
            self.mismatch = (
                f"the picked window ({self.visible[2]}x{self.visible[3]}) matches no single window of the app "
                f"({sizes}), so the brain gets a picture but no elements to act on. Was another window picked?"
            )
        return placed
