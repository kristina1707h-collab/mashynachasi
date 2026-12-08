# -*- coding: utf-8 -*-
"""Генерує фіолетові стікери Тенси (WEBP 512 px) у assets/stickers/.
Свої справжні стікери можна підключити через /setmedia sticker:ім'я — вони мають пріоритет."""
import os
from PIL import Image, ImageDraw, ImageFont

OUT = os.path.join(os.path.dirname(__file__), "..", "assets", "stickers")
VIOLET, DEEP, CREAM, LAV = (91, 42, 158), (62, 24, 120), (255, 246, 229), (217, 201, 245)
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
STICKERS = {
    "hi": ("Hi!", "Тенса на зв’язку"),
    "gotit": ("Got it?", "You’ve got this"),
    "proud": ("Proud", "of you"),
    "yay": ("Yay!", "новий рівень"),
    "tensa": ("Тенса", "на зв’язку"),
    "wegotyou": ("We got", "you"),
}


def heart(d, cx, cy, s, fill):
    r = s // 2
    d.ellipse([cx - s, cy - r, cx, cy + r], fill=fill)
    d.ellipse([cx, cy - r, cx + s, cy + r], fill=fill)
    d.polygon([(cx - s, cy + r // 3), (cx + s, cy + r // 3), (cx, cy + s + r)], fill=fill)


def make(name, big, small):
    W, H, S = 512, 340, 2
    im = Image.new("RGBA", (W * S, H * S), (0, 0, 0, 0))
    d = ImageDraw.Draw(im)
    d.rounded_rectangle([16 * S, 28 * S, (W - 16) * S, (H - 12) * S], radius=70 * S, fill=DEEP)
    d.rounded_rectangle([10 * S, 18 * S, (W - 22) * S, (H - 24) * S], radius=70 * S, fill=VIOLET,
                        outline=LAV, width=6 * S)
    fb = ImageFont.truetype(FONT, 104 * S)
    while d.textlength(big, font=fb) > (W - 90) * S:
        fb = ImageFont.truetype(FONT, int(fb.size / S - 6) * S)
    fs = ImageFont.truetype(FONT, 34 * S)
    d.text((W * S // 2 - 6 * S, 130 * S), big, font=fb, fill=CREAM, anchor="mm")
    d.text((W * S // 2 - 6 * S, 232 * S), small, font=fs, fill=LAV, anchor="mm")
    heart(d, 70 * S, 70 * S, 16 * S, LAV)
    im = im.resize((W, H), Image.LANCZOS)
    path = os.path.join(OUT, f"{name}.webp")
    im.save(path, "WEBP", quality=90)
    return path


if __name__ == "__main__":
    os.makedirs(OUT, exist_ok=True)
    for k, (a, b) in STICKERS.items():
        p = make(k, a, b)
        print(p, os.path.getsize(p))
