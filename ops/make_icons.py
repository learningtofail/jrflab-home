"""Render the PWA icons into web/pwa/. Run by hand when the logo changes; the PNGs are committed.

Needs Pillow and the Archivo Black font (the nearest match to the site's Archivo 800 wordmark).
"""
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

OUT = Path(__file__).resolve().parents[1] / "web" / "pwa"
FONT = "/usr/share/fonts/truetype/google-fonts/ofl/archivoblack/ArchivoBlack-Regular.ttf"
TOP, MID, BOTTOM = (46, 11, 99), (74, 20, 140), (124, 58, 237)   # --hero-1, --hero-2, --hero-3
SUN = (255, 210, 63)                                              # --sun


def background(size):
    img = Image.new("RGB", (size, size))
    px = img.load()
    for y in range(size):
        for x in range(size):
            t = (x + y) / (2 * size - 2)
            a, b, k = (TOP, MID, t * 2) if t < 0.5 else (MID, BOTTOM, (t - 0.5) * 2)
            px[x, y] = tuple(round(a[i] + (b[i] - a[i]) * k) for i in range(3))
    return img


def mark(size, text_share):
    """Gradient square with 'jrf' and a sun-coloured full stop, text_share of the width."""
    img = background(size)
    d = ImageDraw.Draw(img)
    fs = int(size * text_share)
    font = ImageFont.truetype(FONT, fs)
    dot = max(2, int(fs * 0.16))
    gap = int(fs * 0.05)
    track = int(fs * 0.04)
    widths = [d.textlength(ch, font=font) for ch in "jrf"]
    boxes = [d.textbbox((0, 0), ch, font=font) for ch in "jrf"]
    top = min(b[1] for b in boxes)
    bottom = max(b[3] for b in boxes)
    h = bottom - top
    w = sum(widths) + track * 2
    total = w + gap + dot
    x = (size - total) / 2
    y = (size - h) / 2 - top
    for ch, cw in zip("jrf", widths):
        d.text((x, y), ch, font=font, fill="white")
        x += cw + track
    base = y + bottom - (bottom - max(b[3] for b in boxes[1:]))   # baseline of r and f
    d.ellipse((x - track + gap, base - dot, x - track + gap + dot, base), fill=SUN)
    return img


def rounded(img, radius_share=0.22):
    mask = Image.new("L", img.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, *img.size), radius=int(img.size[0] * radius_share), fill=255)
    out = Image.new("RGBA", img.size, (0, 0, 0, 0))
    out.paste(img, mask=mask)
    return out


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    big = mark(1024, 0.42)
    for size in (192, 512):
        rounded(big.resize((size, size), Image.LANCZOS)).save(OUT / f"icon-{size}.png")
    # Maskable: full bleed, text kept inside the central safe zone (about 60% of the width).
    mark(1024, 0.30).resize((512, 512), Image.LANCZOS).save(OUT / "icon-maskable-512.png")
    # iOS: opaque full-bleed square, the system rounds it.
    big.resize((180, 180), Image.LANCZOS).save(OUT / "apple-touch-icon.png")
    rounded(big.resize((64, 64), Image.LANCZOS)).resize((32, 32), Image.LANCZOS).save(OUT / "favicon-32.png")


if __name__ == "__main__":
    main()
