# /// script
# requires-python = ">=3.11"
# dependencies = ["PyQt6>=6.10"]
# ///
"""Draws the MERLIN app icon and writes it as an .icns file (macOS only: uses iconutil)."""

import subprocess
import sys
import tempfile
from pathlib import Path

from PyQt6.QtCore import QRectF, Qt
from PyQt6.QtGui import QColor, QImage, QLinearGradient, QPainter, QPainterPath, QPen

SIZE = 1024


def draw():
    img = QImage(SIZE, SIZE, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.transparent)
    p = QPainter(img)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)

    # macOS icon grid: 824px rounded square centred on a 1024 canvas
    body = QRectF(100, 100, 824, 824)
    path = QPainterPath()
    path.addRoundedRect(body, 185, 185)
    bg = QLinearGradient(0, 100, 0, 924)
    bg.setColorAt(0, QColor("#2b2b2e"))
    bg.setColorAt(1, QColor("#0b0b0c"))
    p.fillPath(path, bg)

    # 2x2 wall of screens; one "on air" with the green audio border
    pad, gap = 150, 36
    cell_w = (824 - 2 * pad + 100 - gap) / 2
    cell_h = cell_w * 9 / 16
    top = 100 + (824 - (2 * cell_h + gap)) / 2 - 40
    fills = [("#1f6feb", "#0d3b85"), ("#d29922", "#7a5410"), ("#a371f7", "#4c2a85"), ("#3fb950", "#1a5c27")]
    for i, (c1, c2) in enumerate(fills):
        x = 100 + pad - 50 + (i % 2) * (cell_w + gap)
        y = top + (i // 2) * (cell_h + gap)
        r = QRectF(x, y, cell_w, cell_h)
        g = QLinearGradient(x, y, x + cell_w, y + cell_h)
        g.setColorAt(0, QColor(c1))
        g.setColorAt(1, QColor(c2))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(g)
        p.drawRoundedRect(r, 14, 14)
        if i == 0:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor("#30d158"), 14))
            p.drawRoundedRect(r.adjusted(-10, -10, 10, 10), 20, 20)

    # red tally/clock bar under the wall
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(QColor("#ff453a"))
    p.drawRoundedRect(QRectF(330, top + 2 * cell_h + gap + 70, 364, 34), 17, 17)
    p.end()
    return img


def main():
    out = Path(sys.argv[1])
    img = draw()
    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "icon.iconset"
        iconset.mkdir()
        for size in (16, 32, 128, 256, 512):
            for scale in (1, 2):
                px = size * scale
                name = f"icon_{size}x{size}{'@2x' if scale == 2 else ''}.png"
                img.scaled(px, px, Qt.AspectRatioMode.KeepAspectRatio,
                           Qt.TransformationMode.SmoothTransformation).save(str(iconset / name))
        subprocess.run(["iconutil", "-c", "icns", str(iconset), "-o", str(out)], check=True)


if __name__ == "__main__":
    main()
