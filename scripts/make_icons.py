"""
Draws the panel's app icons (panel/static/icons/), for its home-screen app, the browser tab and the notifications:
    python scripts/make_icons.py
Twin spark: a large four-point spark, a small one above it and a dot, in white on a sunset gradient (orange to violet)
with a soft light from the top left. Drawn 4 times larger and scaled down, for smooth edges.
"maskable" and the iPhone's fill the whole square: Android and iOS cut it to their own shape (a circle, a squircle).
The mark keeps within the middle 80%, so nothing of it is cut off.
The badge is the mark alone, white on nothing: Android draws it as a silhouette in the status bar.
The notifications' icon is a queue in the gradient, on nothing; "monochrome" is the mark in white where maskable has it.
"""
import os

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "panel", "static", "icons")
GRADIENT = ((255, 148, 96), (184, 71, 220))  # #ff9460, top left, to #b847dc, bottom right
SCALE = 4


def spark(cx, cy, r, pinch, steps=24):
    """A four-point spark's outline, in a 100 box: each side a curve pulled in towards the middle by pinch."""
    q = r * pinch
    corners = [(cx, cy - r), (cx + r, cy), (cx, cy + r), (cx - r, cy)]
    pulls = [(cx + q, cy - q), (cx + q, cy + q), (cx - q, cy + q), (cx - q, cy - q)]
    points = []
    for n, (start, pull) in enumerate(zip(corners, pulls)):
        end = corners[(n + 1) % 4]
        for step in range(steps):
            t = step / steps
            points.append(tuple((1 - t) ** 2 * a + 2 * (1 - t) * t * b + t ** 2 * c for a, b, c in zip(start, pull, end)))
    return points


def mark(size, box=(0, 100)):
    """The mark as a mask (L) of size: box is the part of the 100 box that fills it (the badge zooms in)."""
    low, high = box
    to = lambda points: [((x - low) / (high - low) * size, (y - low) / (high - low) * size) for x, y in points]
    shape = Image.new("L", (size, size), 0)
    draw = ImageDraw.Draw(shape)
    draw.polygon(to(spark(45, 55, 25, 0.15)), fill=255)
    draw.polygon(to(spark(71, 28, 9.5, 0.16)), fill=255)
    (x, y), = to([(73, 70)])
    r = 3.4 / (high - low) * size
    dot = Image.new("L", (size, size), 0)
    ImageDraw.Draw(dot).ellipse((x - r, y - r, x + r, y + r), fill=191)  # 75%, as in the drawing
    return Image.fromarray(np.maximum(np.asarray(shape), np.asarray(dot)))


def background(size):
    """The gradient, along a line from the top left towards the bottom a little right, and the light on it."""
    y, x = np.mgrid[0:size, 0:size] / max(1, size - 1)
    t = np.clip((x * 0.35 + y) / (0.35 ** 2 + 1), 0, 1)[..., None]
    rgb = np.array(GRADIENT[0]) * (1 - t) + np.array(GRADIENT[1]) * t
    light = np.clip(1 - np.hypot(x - 0.28, y - 0.12) / 0.75, 0, 1)[..., None] * 0.22
    rgb = rgb * (1 - light) + 255 * light
    return Image.fromarray(rgb.round().astype(np.uint8), "RGB").convert("RGBA")


def draw(size, full):
    """The icon: a rounded tile on nothing, or (full) the whole square, for a system that cuts its own shape."""
    big = size * SCALE
    icon = background(big)
    shape = mark(big)
    # A soft shadow under the mark, a little down.
    shadow = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    shadow.putalpha(shape.point(lambda v: v * 0.28).filter(ImageFilter.GaussianBlur(big * 0.016)))
    icon.alpha_composite(shadow, (0, round(big * 0.016)))
    icon.alpha_composite(_white(shape))
    if not full:
        tile = Image.new("L", (big, big), 0)
        ImageDraw.Draw(tile).rounded_rectangle((0, 0, big - 1, big - 1), radius=round(big * 0.23), fill=255)
        icon.putalpha(tile)
    return icon.resize((size, size), Image.LANCZOS)


def _white(shape):
    white = Image.new("RGBA", shape.size, (255, 255, 255, 0))
    white.putalpha(shape)
    return white


def badge(size):
    """
    The notifications' badge (panel/push.py): the mark alone, white on nothing, filling it. Android draws it in the
    status bar and on each notification's header as a silhouette, in a colour of its own: only its shape counts.
    """
    big = size * SCALE
    return _white(mark(big, box=(14, 86))).resize((size, size), Image.LANCZOS)


def queue(size):
    """
    Each notification's own picture (panel/static/sw.js): a queue, three lines with a play mark at the last, in the
    icon's gradient on nothing. Without one, Chrome on Android puts the first letter of the panel's address, in a grey
    circle, in its place.
    """
    big = size * SCALE
    to = lambda value: value / 100 * big
    shape = Image.new("L", (big, big), 0)
    draw = ImageDraw.Draw(shape)
    for top, right in ((18, 88), (40, 88), (62, 50)):
        draw.rounded_rectangle((to(10), to(top), to(right), to(top + 11)), radius=to(5.5), fill=255)
    draw.polygon([(to(62), to(58)), (to(62), to(90)), (to(90), to(74))], fill=255)
    icon = background(big)
    icon.putalpha(shape)
    return icon.resize((size, size), Image.LANCZOS)


def monochrome(size):
    """
    The manifest's "monochrome" icon: the mark in white on nothing, where the maskable one has it (the middle 80%), for
    a system that draws app icons in one colour of its own (Android's themed icons).
    """
    big = size * SCALE
    return _white(mark(big)).resize((size, size), Image.LANCZOS)


def main():
    os.makedirs(OUT, exist_ok=True)
    for name, size, full in (("icon-192.png", 192, False), ("icon-512.png", 512, False), ("maskable-512.png", 512, True),
                             ("apple-touch-icon.png", 180, True), ("favicon-32.png", 32, False)):
        draw(size, full).save(os.path.join(OUT, name), optimize=True)
        print(os.path.join(OUT, name))
    for name, image in (("badge-96.png", badge(96)), ("queue-192.png", queue(192)),
                        ("monochrome-512.png", monochrome(512))):
        image.save(os.path.join(OUT, name), optimize=True)
        print(os.path.join(OUT, name))


if __name__ == "__main__":
    main()
