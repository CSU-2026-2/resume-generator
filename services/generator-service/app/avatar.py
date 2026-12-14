"""Avatar rendered from the initials; it is the CPU-heavy part of one generation."""
from __future__ import annotations

import base64
import colorsys
import hashlib
import io
import re

from PIL import Image, ImageDraw, ImageFont

from app.config import DEFAULT_FONT

_WORD = re.compile(r"\S+")


def initials(full_name: str) -> str:
    words = _WORD.findall(full_name)
    return "".join(word[0].upper() for word in words[:2]) or "?"


def avatar_png(full_name: str, *, size: int, font_path: str = DEFAULT_FONT) -> bytes:
    digest = hashlib.sha256(full_name.strip().lower().encode("utf-8")).digest()
    hue = int.from_bytes(digest[:2], "big") % 360 / 360
    top = _rgb(colorsys.hls_to_rgb(hue, 0.38, 0.62))
    bottom = _rgb(colorsys.hls_to_rgb(hue, 0.26, 0.72))
    image = Image.new("RGB", (size, size))
    draw = ImageDraw.Draw(image)
    for y in range(size):
        draw.line([(0, y), (size, y)], fill=_blend(top, bottom, y / max(size - 1, 1)))
    ring = max(size // 48, 1)
    inset = ring * 3
    draw.ellipse([inset, inset, size - 1 - inset, size - 1 - inset], outline=(255, 255, 255), width=ring)
    font = _font(font_path, int(size * 0.42))
    draw.text((size / 2, size / 2), initials(full_name), font=font, fill=(255, 255, 255), anchor="mm")
    buffer = io.BytesIO()
    image.save(buffer, "PNG", optimize=True)
    return buffer.getvalue()


def avatar_data_uri(full_name: str, *, size: int, font_path: str = DEFAULT_FONT) -> str:
    encoded = base64.b64encode(avatar_png(full_name, size=size, font_path=font_path)).decode("ascii")
    return f"data:image/png;base64,{encoded}"


def _font(font_path: str, size: int) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    try:
        return ImageFont.truetype(font_path, size)
    except OSError:
        return ImageFont.load_default(size=size)


def _rgb(color: tuple[float, float, float]) -> tuple[int, int, int]:
    return tuple(round(channel * 255) for channel in color)  # type: ignore[return-value]


def _blend(a: tuple[int, ...], b: tuple[int, ...], ratio: float) -> tuple[int, ...]:
    return tuple(round(x + (y - x) * ratio) for x, y in zip(a, b))
