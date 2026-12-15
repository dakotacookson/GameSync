"""Render SaveFerry's ship icon to assets/saveferry.ico and assets/saveferry.png.

Developer tool only (needs Pillow); the app itself never imports it. The same shapes, in a 24-unit
square, are drawn as SVG in assets/saveferry.svg, the web UI, the hub page and the Android vectors:
keep them in step when the design changes.
"""
import math
import os

from PIL import Image, ImageDraw

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT = os.path.join(ROOT, "assets")
DEEP, SEA, BRASS, WHITE = (11, 47, 72), (19, 165, 179), (242, 196, 109), (255, 255, 255)
S = 1024                     # drawn large, then scaled down for smooth edges


def u(*pts):
    """24-unit coordinates to pixels."""
    return [(x * S / 24, y * S / 24) for x, y in pts]


def render():
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    # Background: a rounded square shading from deep sea (top left) to teal (bottom right).
    grad = Image.new("RGBA", (S, S))
    px = grad.load()
    for y in range(S):
        for x in range(S):
            t = (x + y) / (2 * S)
            px[x, y] = tuple(round(DEEP[i] + (SEA[i] - DEEP[i]) * t) for i in range(3)) + (255,)
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, S - 1, S - 1), radius=S * 0.22, fill=255)
    img.paste(grad, (0, 0), mask)

    d = ImageDraw.Draw(img)
    d.polygon(u((3.5, 14.5), (20.5, 14.5), (17.9, 19.1), (17.2, 19.9), (6.8, 19.9), (6.1, 19.1)), fill=WHITE)  # hull
    d.rectangle([*u((11.4, 3.0))[0], *u((12.6, 14.5))[0]], fill=WHITE)                                   # mast
    d.polygon(u((13.2, 4.6), (19.0, 13.3), (13.2, 13.3)), fill=WHITE)                                    # mainsail
    d.polygon(u((10.8, 6.6), (10.8, 13.3), (6.2, 13.3)), fill=WHITE)                                     # jib
    d.polygon(u((12.6, 3.0), (15.6, 3.9), (12.6, 4.8)), fill=BRASS)                                      # pennant
    # One continuous wave under the hull.
    pts = [((3 + t / 100 * 18) * S / 24, (21.6 + 0.55 * math.sin(t / 100 * 18 / 3.6 * 2 * math.pi)) * S / 24)
           for t in range(101)]
    d.line(pts, fill=(255, 255, 255, 190), width=round(S / 24 * 0.95), joint="curve")
    return img


def main():
    os.makedirs(OUT, exist_ok=True)
    big = render()
    big.resize((512, 512), Image.LANCZOS).save(os.path.join(OUT, "saveferry.png"))
    big.resize((256, 256), Image.LANCZOS).save(
        os.path.join(OUT, "saveferry.ico"), sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
    print("wrote", OUT)


if __name__ == "__main__":
    main()
