#!/usr/bin/env python3
"""Host-side 212x104 preview of the Inkplate change-column layout.

Not used by firmware. Draws the same coordinates as firmware/src/display_ui.cpp
with a 5x7 bitmap font approximating the default Adafruit GFX font.
"""

from __future__ import annotations

import argparse
import struct
import zlib
from pathlib import Path

WIDTH = 212
HEIGHT = 104
WHITE = (255, 255, 255)
BLACK = (0, 0, 0)
RED = (200, 16, 16)

# 5x7 glyphs, 5 columns, LSB at the top. Classic GFX-style shapes.
FONT = {
    " ": [0x00, 0x00, 0x00, 0x00, 0x00],
    "-": [0x08, 0x08, 0x08, 0x08, 0x08],
    ".": [0x00, 0x60, 0x60, 0x00, 0x00],
    ":": [0x00, 0x36, 0x36, 0x00, 0x00],
    ">": [0x41, 0x22, 0x14, 0x08, 0x00],
    "+": [0x08, 0x08, 0x3E, 0x08, 0x08],
    "0": [0x3E, 0x51, 0x49, 0x45, 0x3E],
    "1": [0x00, 0x42, 0x7F, 0x40, 0x00],
    "2": [0x42, 0x61, 0x51, 0x49, 0x46],
    "3": [0x21, 0x41, 0x45, 0x4B, 0x31],
    "4": [0x18, 0x14, 0x12, 0x7F, 0x10],
    "5": [0x27, 0x45, 0x45, 0x45, 0x39],
    "6": [0x3C, 0x4A, 0x49, 0x49, 0x30],
    "7": [0x01, 0x71, 0x09, 0x05, 0x03],
    "8": [0x36, 0x49, 0x49, 0x49, 0x36],
    "9": [0x06, 0x49, 0x49, 0x29, 0x1E],
    "A": [0x7E, 0x11, 0x11, 0x11, 0x7E],
    "B": [0x7F, 0x49, 0x49, 0x49, 0x36],
    "C": [0x3E, 0x41, 0x41, 0x41, 0x22],
    "D": [0x7F, 0x41, 0x41, 0x22, 0x1C],
    "E": [0x7F, 0x49, 0x49, 0x49, 0x41],
    "F": [0x7F, 0x09, 0x09, 0x09, 0x01],
    "G": [0x3E, 0x41, 0x49, 0x49, 0x7A],
    "H": [0x7F, 0x08, 0x08, 0x08, 0x7F],
    "I": [0x00, 0x41, 0x7F, 0x41, 0x00],
    "J": [0x20, 0x40, 0x41, 0x3F, 0x01],
    "K": [0x7F, 0x08, 0x14, 0x22, 0x41],
    "L": [0x7F, 0x40, 0x40, 0x40, 0x40],
    "M": [0x7F, 0x02, 0x0C, 0x02, 0x7F],
    "N": [0x7F, 0x04, 0x08, 0x10, 0x7F],
    "O": [0x3E, 0x41, 0x41, 0x41, 0x3E],
    "P": [0x7F, 0x09, 0x09, 0x09, 0x06],
    "Q": [0x3E, 0x41, 0x51, 0x21, 0x5E],
    "R": [0x7F, 0x09, 0x19, 0x29, 0x46],
    "S": [0x46, 0x49, 0x49, 0x49, 0x31],
    "T": [0x01, 0x01, 0x7F, 0x01, 0x01],
    "U": [0x3F, 0x40, 0x40, 0x40, 0x3F],
    "V": [0x1F, 0x20, 0x40, 0x20, 0x1F],
    "W": [0x3F, 0x40, 0x38, 0x40, 0x3F],
    "X": [0x63, 0x14, 0x08, 0x14, 0x63],
    "Y": [0x07, 0x08, 0x70, 0x08, 0x07],
    "Z": [0x61, 0x51, 0x49, 0x45, 0x43],
    "_": [0x40, 0x40, 0x40, 0x40, 0x40],
    "a": [0x20, 0x54, 0x54, 0x54, 0x78],
    "c": [0x38, 0x44, 0x44, 0x44, 0x20],
    "d": [0x38, 0x44, 0x44, 0x48, 0x7F],
    "e": [0x38, 0x54, 0x54, 0x54, 0x18],
    "g": [0x08, 0x54, 0x54, 0x54, 0x3C],
    "i": [0x00, 0x44, 0x7D, 0x40, 0x00],
    "k": [0x7F, 0x10, 0x28, 0x44, 0x00],
    "m": [0x7C, 0x04, 0x18, 0x04, 0x78],
    "n": [0x7C, 0x08, 0x04, 0x04, 0x78],
    "o": [0x38, 0x44, 0x44, 0x44, 0x38],
    "p": [0x7C, 0x14, 0x14, 0x14, 0x08],
    "r": [0x7C, 0x08, 0x04, 0x04, 0x08],
    "s": [0x48, 0x54, 0x54, 0x54, 0x20],
    "t": [0x04, 0x3F, 0x44, 0x40, 0x20],
    "y": [0x0C, 0x50, 0x50, 0x50, 0x3C],
    "z": [0x44, 0x64, 0x54, 0x4C, 0x44],
}


def text_width(text: str, size: int) -> int:
    return len(text) * 6 * size


def change_col_text_x(width_px: int) -> int:
    return 161 + (50 - width_px) // 2


class Canvas:
    def __init__(self) -> None:
        self.pixels = [[WHITE for _ in range(WIDTH)] for _ in range(HEIGHT)]

    def put(self, x: int, y: int, color: tuple[int, int, int]) -> None:
        if 0 <= x < WIDTH and 0 <= y < HEIGHT:
            self.pixels[y][x] = color

    def hline(self, x: int, y: int, w: int, color: tuple[int, int, int]) -> None:
        for i in range(w):
            self.put(x + i, y, color)

    def rect(self, x: int, y: int, w: int, h: int, color: tuple[int, int, int]) -> None:
        self.hline(x, y, w, color)
        self.hline(x, y + h - 1, w, color)
        for i in range(h):
            self.put(x, y + i, color)
            self.put(x + w - 1, y + i, color)

    def draw_text(self, text: str, x: int, y: int, size: int, color: tuple[int, int, int]) -> None:
        cursor = x
        for char in text:
            glyph = FONT.get(char, FONT[" "])
            for col, bits in enumerate(glyph):
                for row in range(7):
                    if bits & (1 << row):
                        for dx in range(size):
                            for dy in range(size):
                                self.put(cursor + col * size + dx, y + row * size + dy, color)
            cursor += 6 * size

    def save_png(self, path: Path) -> None:
        raw = bytearray()
        for row in self.pixels:
            raw.append(0)
            for red, green, blue in row:
                raw.extend((red, green, blue))

        def chunk(tag: bytes, data: bytes) -> bytes:
            return (
                struct.pack(">I", len(data))
                + tag
                + data
                + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
            )

        path.write_bytes(
            b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", struct.pack(">IIBBBBB", WIDTH, HEIGHT, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(raw), 9))
            + chunk(b"IEND", b"")
        )


def draw_header(canvas: Canvas, clock: str) -> None:
    canvas.draw_text("STANIATKI -> KRAKOW", 2, 3, 1, BLACK)
    canvas.draw_text(clock, WIDTH - 2 - text_width(clock, 1), 3, 1, BLACK)
    canvas.hline(0, 14, WIDTH, BLACK)


def draw_column(canvas: Canvas, perm: str, perm_size: int, perm_red: bool, temp: str, temp_size: int, temp_red: bool) -> None:
    canvas.rect(160, 15, 52, 89, BLACK)
    canvas.hline(160, 59, 52, BLACK)
    canvas.draw_text("ZMIANA", change_col_text_x(text_width("ZMIANA", 1)), 24, 1, BLACK)
    canvas.draw_text("TYMCZ", change_col_text_x(text_width("TYMCZ", 1)), 68, 1, BLACK)
    perm_y = 34 if perm_size == 2 else 38
    temp_y = 78 if temp_size == 2 else 82
    canvas.draw_text(perm, change_col_text_x(text_width(perm, perm_size)), perm_y, perm_size, RED if perm_red else BLACK)
    canvas.draw_text(temp, change_col_text_x(text_width(temp, temp_size)), temp_y, temp_size, RED if temp_red else BLACK)


def render_normal() -> Canvas:
    canvas = Canvas()
    draw_header(canvas, "16:52")
    canvas.draw_text("16:45", 2, 22, 4, RED)
    canvas.draw_text("+20m", 2, 58, 2, RED)
    canvas.draw_text("17:40", 2, 80, 2, BLACK)
    draw_column(canvas, "73d", 2, False, "10d", 2, False)
    return canvas


def render_alert() -> Canvas:
    canvas = Canvas()
    draw_header(canvas, "07:15")
    canvas.draw_text("08:14", 2, 22, 4, RED)
    canvas.draw_text("ODWOLANY", 2, 58, 2, RED)
    canvas.draw_text("09:02", 2, 80, 2, RED)
    canvas.draw_text("+100m", 68, 80, 2, RED)
    draw_column(canvas, "dzis", 2, True, "do 6.02", 1, True)
    return canvas


def render_empty() -> Canvas:
    canvas = Canvas()
    draw_header(canvas, "23:40")
    canvas.draw_text("Brak", 2, 32, 2, BLACK)
    canvas.draw_text("pociagow", 2, 52, 2, BLACK)
    canvas.draw_text("23:40", 2, 72, 1, BLACK)
    draw_column(canvas, "73d", 2, False, "10d", 2, False)
    return canvas


def render_error(detail: str) -> Canvas:
    canvas = Canvas()
    canvas.draw_text("BLAD POLACZENIA", 2, 28, 2, RED)
    combined = f"{detail} retry 5 min"
    if len(combined) <= 35:
        canvas.draw_text(combined, 2, 52, 1, BLACK)
    else:
        canvas.draw_text(detail, 2, 52, 1, BLACK)
        canvas.draw_text("retry 5 min", 2, 68, 1, BLACK)
    return canvas


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out-dir", default="docs/img")
    args = parser.parse_args()
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    render_normal().save_png(out_dir / "inkplate-change-normal.png")
    render_alert().save_png(out_dir / "inkplate-change-alert.png")
    render_empty().save_png(out_dir / "inkplate-change-empty.png")
    render_error("-11 READ_TIMEOUT").save_png(out_dir / "inkplate-error-read-timeout.png")
    render_error("-1 CONNECTION_REFUSED").save_png(
        out_dir / "inkplate-error-connection-refused.png"
    )
    render_error("WIFI_TIMEOUT").save_png(out_dir / "inkplate-error-wifi-timeout.png")
    print(f"wrote previews in {out_dir}")


if __name__ == "__main__":
    main()
