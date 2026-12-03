"""Generate the Windows icon set for the app (stdlib only, no Pillow).

    py -3 packaging/make_icon.py

Writes two multi-size ``.ico`` files into ``vpngate/``:

* ``icon.ico``         the app icon: a blue shield badge with a keyhole
* ``icon-active.ico``  tray, connected: the same badge in green
* ``icon-offline.ico`` tray, not connected: the same badge in red

Each file carries 16, 20, 24, 32, 40, 48, 64, 128 and 256 px frames as 32-bit
DIBs (the format Explorer, the taskbar and Shell_NotifyIcon all read), so one
file serves the installer, the exe, the window and the tray.

The art is drawn from signed-distance shapes with 4x4 supersampling: a rounded
square with a vertical gradient, a white shield, and a keyhole knocked out of
the shield. Everything is computed here so the repository needs no binary
source artwork.
"""

from __future__ import annotations

import struct
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT_DIR = ROOT / "vpngate"

SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)

IDLE = ((0x3A, 0x8B, 0xF6), (0x1B, 0x4E, 0xB8))
ACTIVE = ((0x3F, 0xC1, 0x7A), (0x18, 0x7A, 0x45))
OFFLINE = ((0xF0, 0x62, 0x5D), (0xA8, 0x2A, 0x2A))
WHITE = (0xF4, 0xF9, 0xFF)


# -- geometry -------------------------------------------------------------


def _rounded_rect(nx: float, ny: float, margin: float, radius: float) -> bool:
    lo, hi = margin, 1.0 - margin
    if nx < lo or nx > hi or ny < lo or ny > hi:
        return False
    dx = max(lo + radius - nx, nx - (hi - radius), 0.0)
    dy = max(lo + radius - ny, ny - (hi - radius), 0.0)
    return dx * dx + dy * dy <= radius * radius


def _shield_polygon(steps: int = 26) -> list[tuple[float, float]]:
    """Shield outline: flat rounded top, straight sides, a curved point."""
    left, right = 0.208, 0.792
    top, shoulder, tip = 0.186, 0.485, 0.842
    points: list[tuple[float, float]] = [
        (left, top + 0.055),
        (left + 0.035, top),
        (right - 0.035, top),
        (right, top + 0.055),
        (right, shoulder),
    ]
    for index in range(1, steps + 1):
        t = index / steps
        x = (1 - t) ** 2 * right + 2 * (1 - t) * t * right + t * t * 0.5
        y = (1 - t) ** 2 * shoulder + 2 * (1 - t) * t * 0.705 + t * t * tip
        points.append((x, y))
    for index in range(steps, 0, -1):
        t = index / steps
        x = (1 - t) ** 2 * left + 2 * (1 - t) * t * left + t * t * 0.5
        y = (1 - t) ** 2 * shoulder + 2 * (1 - t) * t * 0.705 + t * t * tip
        points.append((x, y))
    return points


_SHIELD = _shield_polygon()


def _inside(polygon: list[tuple[float, float]], nx: float, ny: float) -> bool:
    """Even-odd point-in-polygon; exact for the shield's straight edges."""
    inside = False
    count = len(polygon)
    for index in range(count):
        x1, y1 = polygon[index]
        x2, y2 = polygon[(index + 1) % count]
        if (y1 > ny) != (y2 > ny):
            x_at = x1 + (ny - y1) * (x2 - x1) / (y2 - y1)
            if nx < x_at:
                inside = not inside
    return inside


def _keyhole(nx: float, ny: float) -> bool:
    cx, cy, radius = 0.5, 0.405, 0.068
    dx, dy = nx - cx, ny - cy
    if dx * dx + dy * dy <= radius * radius:
        return True
    # A tapered slot under the circle, the way a physical keyhole reads.
    if cy <= ny <= 0.585:
        half = radius * (1.0 - 0.35 * (ny - cy) / (0.585 - cy))
        return abs(dx) <= half * 0.85
    return False


def _shade(nx: float, ny: float, ramp) -> tuple[int, int, int, int] | None:
    if not _rounded_rect(nx, ny, 0.015, 0.235):
        return None
    top, bottom = ramp
    t = min(1.0, max(0.0, (ny - 0.015) / 0.97))
    body = tuple(int(round(a + (b - a) * t)) for a, b in zip(top, bottom))
    if _inside(_SHIELD, nx, ny) and not _keyhole(nx, ny):
        return (*WHITE, 255)
    return (*body, 255)


def render(size: int, ramp, samples: int = 4) -> list[tuple[int, int, int, int]]:
    """Rasterize one square frame as RGBA rows (top-down)."""
    step = 1.0 / (size * samples)
    total = samples * samples
    pixels: list[tuple[int, int, int, int]] = []
    for y in range(size):
        for x in range(size):
            acc = [0, 0, 0, 0]
            for sy in range(samples):
                ny = (y * samples + sy + 0.5) * step
                for sx in range(samples):
                    nx = (x * samples + sx + 0.5) * step
                    sample = _shade(nx, ny, ramp)
                    if sample is None:
                        continue
                    acc[0] += sample[0]
                    acc[1] += sample[1]
                    acc[2] += sample[2]
                    acc[3] += sample[3]
            if acc[3] == 0:
                pixels.append((0, 0, 0, 0))
            else:
                # Straight-alpha average over covered samples keeps edges soft.
                covered = acc[3] // 255 or 1
                pixels.append(
                    (
                        acc[0] // covered,
                        acc[1] // covered,
                        acc[2] // covered,
                        acc[3] // total,
                    )
                )
    return pixels


def _dib(pixels: list[tuple[int, int, int, int]], size: int) -> bytes:
    """BITMAPINFOHEADER + bottom-up BGRA + AND mask, as an ICO image entry."""
    header = struct.pack(
        "<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, 0, 0, 0, 0, 0
    )
    rows = bytearray()
    for y in range(size - 1, -1, -1):
        for x in range(size):
            r, g, b, a = pixels[y * size + x]
            rows += bytes((b, g, r, a))
    mask_row = ((size + 31) // 32) * 4
    return header + bytes(rows) + b"\x00" * (mask_row * size)


def write_ico(path: Path, ramp) -> None:
    frames = [(size, _dib(render(size, ramp), size)) for size in SIZES]
    header = struct.pack("<HHH", 0, 1, len(frames))
    offset = len(header) + 16 * len(frames)
    entries = bytearray()
    payload = bytearray()
    for size, data in frames:
        entries += struct.pack(
            "<BBBBHHII",
            0 if size >= 256 else size,
            0 if size >= 256 else size,
            0,
            0,
            1,
            32,
            len(data),
            offset + len(payload),
        )
        payload += data
    path.write_bytes(header + bytes(entries) + bytes(payload))


def preview(path: Path, size: int = 32) -> None:
    """Print one frame as block art so the shape can be checked in a terminal."""
    pixels = render(size, IDLE, samples=1)
    shades = " .:-=+*#%@"
    for y in range(0, size, 1):
        line = ""
        for x in range(0, size, 1):
            r, g, b, a = pixels[y * size + x]
            if a < 40:
                line += "  "
                continue
            lum = (r + g + b) / 3 / 255
            line += shades[min(len(shades) - 1, int(lum * (len(shades) - 1)))] * 2
        print(line)


def main() -> int:
    write_ico(OUT_DIR / "icon.ico", IDLE)
    write_ico(OUT_DIR / "icon-active.ico", ACTIVE)
    write_ico(OUT_DIR / "icon-offline.ico", OFFLINE)
    for name in ("icon.ico", "icon-active.ico", "icon-offline.ico"):
        size = (OUT_DIR / name).stat().st_size
        print(f"wrote vpngate/{name}  ({size // 1024} KiB, {len(SIZES)} frames)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
