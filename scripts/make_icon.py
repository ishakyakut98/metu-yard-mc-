"""packaging/icon.png'yi (1024x1024) bağımlılıksız üretir: lacivert yuvarlak kare üstünde beyaz "B".

Tauri (`npx tauri icon packaging/icon.png`) ve .mcpb aynı dosyayı kullanır.
"""

from __future__ import annotations

import struct
import sys
import zlib
from pathlib import Path

N = 1024
BG = (0, 51, 141)       # lacivert
FG = (255, 255, 255)
RADIUS = 200


def inside_rounded(x: int, y: int) -> bool:
    cx = min(max(x, RADIUS), N - 1 - RADIUS)
    cy = min(max(y, RADIUS), N - 1 - RADIUS)
    return (x - cx) ** 2 + (y - cy) ** 2 <= RADIUS ** 2


def in_b(x: int, y: int) -> bool:
    left, top, bottom, stroke = 300, 230, 794, 96
    mid = (top + bottom) // 2
    if left <= x < left + stroke and top <= y < bottom:
        return True
    for y0, y1, r_out in ((top, mid + stroke // 2, 0), (mid - stroke // 2, bottom, 1)):
        h = y1 - y0
        ro = h / 2
        ri = ro - stroke
        cx = left + 190 + (40 if r_out else 0)
        cy = y0 + ro
        if x < cx:
            if left <= x and (y0 <= y < y0 + stroke or y1 - stroke <= y < y1):
                return True
        else:
            d = ((x - cx) ** 2 + (y - cy) ** 2) ** 0.5
            if ri <= d <= ro:
                return True
    return False


def png(path: Path) -> None:
    rows = bytearray()
    for y in range(N):
        rows.append(0)
        for x in range(N):
            if not inside_rounded(x, y):
                rows += b"\x00\x00\x00\x00"
            elif in_b(x, y):
                rows += bytes(FG) + b"\xff"
            else:
                rows += bytes(BG) + b"\xff"

    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    data = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", N, N, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(rows), 9)) + chunk(b"IEND", b""))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


if __name__ == "__main__":
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(__file__).resolve().parents[1] / "packaging" / "icon.png"
    png(out)
    print(out)
