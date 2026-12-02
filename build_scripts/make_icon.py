from __future__ import annotations

from pathlib import Path
from PIL import Image, ImageDraw


def generate_icon(out_ico: Path, out_png: Path) -> None:
    size = 512
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Dark rounded-square background (#0d1117 with subtle #30363d border)
    pad = 24
    radius = 104
    draw.rounded_rectangle(
        [pad, pad, size - pad, size - pad],
        radius=radius,
        fill=(13, 17, 23, 255),
        outline=(48, 54, 61, 255),
        width=10,
    )

    # Lens outer ring (#58a6ff)
    cx, cy, r = 224, 224, 118
    draw.ellipse([cx - r, cy - r, cx + r, cy + r], outline=(88, 166, 255, 255), width=28)

    # Trace bars inside lens (#3fb950 green, #58a6ff cyan, #d2a8ff purple)
    bar_h = 20
    draw.rounded_rectangle([cx - 64, cy - 48, cx + 52, cy - 48 + bar_h], radius=10, fill=(63, 185, 80, 255))
    draw.rounded_rectangle([cx - 64, cy - 10, cx + 68, cy - 10 + bar_h], radius=10, fill=(88, 166, 255, 255))
    draw.rounded_rectangle([cx - 64, cy + 28, cx + 28, cy + 28 + bar_h], radius=10, fill=(210, 168, 255, 255))

    # Magnifying handle (#58a6ff)
    draw.line([(312, 312), (408, 408)], fill=(88, 166, 255, 255), width=36)
    # Rounded end caps on handle
    for px, py in [(312, 312), (408, 408)]:
        draw.ellipse([px - 18, py - 18, px + 18, py + 18], fill=(88, 166, 255, 255))

    out_png.parent.mkdir(parents=True, exist_ok=True)
    img.save(out_png, format="PNG")
    img.save(out_ico, format="ICO", sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print(f"Generated {out_ico} and {out_png}")


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[1]
    generate_icon(root / "build_scripts" / "tracelens.ico", root / "build_scripts" / "tracelens_512.png")
