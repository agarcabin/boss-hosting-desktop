"""Encode desktop OCR and review screenshots in memory."""
from __future__ import annotations

from io import BytesIO
import struct
import zlib


def encode_bgra_to_png(bgra: bytes, width: int, height: int) -> bytes:
    """Encode top-down 32-bit BGRA pixels into a minimal RGB PNG."""
    if width <= 0 or height <= 0 or len(bgra) < width * height * 4:
        raise ValueError("invalid_bgra_buffer")

    raw_rows = bytearray()
    stride = width * 4
    for y in range(height):
        row_start = y * stride
        row_end = row_start + stride
        rgb = bytearray(width * 3)
        rgb[0::3] = bgra[row_start + 2:row_end:4]
        rgb[1::3] = bgra[row_start + 1:row_end:4]
        rgb[2::3] = bgra[row_start:row_end:4]
        raw_rows.append(0)  # PNG filter type None
        raw_rows.extend(rgb)

    def chunk(tag: bytes, payload: bytes) -> bytes:
        crc = zlib.crc32(tag + payload) & 0xFFFFFFFF
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", ihdr) + chunk(b"IDAT", zlib.compress(raw_rows, 1)) + chunk(b"IEND", b"")


def encode_review_image(bgra: bytes, width: int, height: int) -> tuple[bytes, str, str]:
    """Return encoded bytes, MIME type and filename extension for one review frame."""
    if width <= 0 or height <= 0 or len(bgra) < width * height * 4:
        raise ValueError("invalid_bgra_buffer")
    target_width = min(width, 1200)
    target_height = max(1, round(height * target_width / width))
    try:
        from PIL import Image
    except ImportError:
        if target_width != width:
            sampled = bytearray()
            for y in range(target_height):
                start = (y * height // target_height) * width * 4
                for x in range(target_width):
                    offset = start + (x * width // target_width) * 4
                    sampled.extend(bgra[offset:offset + 4])
            bgra = bytes(sampled)
        return encode_bgra_to_png(bgra, target_width, target_height), "image/png", "png"

    with Image.frombytes("RGB", (width, height), bgra, "raw", "BGRX") as original:
        image = original if target_width == width else original.resize((target_width, target_height), Image.Resampling.LANCZOS)
        try:
            for fmt, mime, ext in (("WEBP", "image/webp", "webp"), ("JPEG", "image/jpeg", "jpg"), ("PNG", "image/png", "png")):
                try:
                    with BytesIO() as output:
                        image.save(output, fmt, quality=75)
                        return output.getvalue(), mime, ext
                except (ImportError, KeyError, OSError):
                    if fmt == "PNG":
                        raise
        finally:
            if image is not original:
                image.close()
    raise RuntimeError("review_image_encoder_unavailable")
