"""Regenerate the personality avatars in app/static/avatars (needs Pillow).
    python -m scripts.make_avatars
"""
from PIL import Image, ImageDraw, ImageFont, ImageFilter

from app.core.ai.personas import PERSONAS

S = 512
FONT = "/usr/share/fonts/opentype/inter/Inter-Bold.otf"


def hex2rgb(h):
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def gradient(c1, c2):
    a, b = hex2rgb(c1), hex2rgb(c2)
    img = Image.new("RGB", (S, S))
    px = img.load()
    for y in range(S):
        for x in range(S):
            t = (x + y) / (2 * S)
            px[x, y] = tuple(int(a[i] + (b[i] - a[i]) * t) for i in range(3))
    return img


def avatar(p):
    img = gradient(*p.colour).convert("RGBA")
    glow = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    ImageDraw.Draw(glow).ellipse((60, 40, 452, 432), fill=(255, 255, 255, 70))
    img.alpha_composite(glow.filter(ImageFilter.GaussianBlur(60)))
    d = ImageDraw.Draw(img)
    ink = (23, 22, 47, 255)
    # antennae
    for x0, x1 in ((206, 176), (306, 336)):
        d.line((x0, 170, x1, 112), fill=(255, 255, 255, 255), width=16)
        d.ellipse((x1 - 20, 92, x1 + 20, 132), fill=(255, 255, 255, 255))
    # head
    d.rounded_rectangle((116, 160, 396, 390), radius=78, fill=(255, 255, 255, 255))
    # eyes + smile
    d.ellipse((186, 236, 230, 288), fill=ink)
    d.ellipse((282, 236, 326, 288), fill=ink)
    d.arc((200, 270, 312, 346), start=20, end=160, fill=ink, width=16)
    if p.key == "challenger":      # determined brows
        d.line((176, 222, 234, 238), fill=ink, width=14)
        d.line((336, 222, 278, 238), fill=ink, width=14)
    if p.key == "researcher":      # glasses
        d.ellipse((168, 222, 248, 302), outline=ink, width=10)
        d.ellipse((264, 222, 344, 302), outline=ink, width=10)
        d.line((248, 258, 264, 258), fill=ink, width=10)
    if p.key in ("hype", "padi"):  # blush
        d.ellipse((150, 290, 186, 316), fill=(255, 120, 150, 200))
        d.ellipse((326, 290, 362, 316), fill=(255, 120, 150, 200))
    if p.key == "coach":           # headband
        d.rectangle((116, 196, 396, 218), fill=hex2rgb(p.colour[0]) + (255,))
    # persona badge
    d.ellipse((356, 356, 488, 488), fill=ink)
    letter = {"coach": "Co", "challenger": "Ch", "padi": "NP"}.get(p.key, p.name[0])
    f = ImageFont.truetype(FONT, 64 if len(letter) == 1 else 46)
    w = d.textlength(letter, font=f)
    d.text((422 - w / 2, 384 if len(letter) == 1 else 394), letter, font=f, fill=(255, 255, 255, 255))
    # rounded square mask
    mask = Image.new("L", (S, S), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, S, S), radius=120, fill=255)
    out = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    out.paste(img, (0, 0), mask)
    return out.resize((256, 256), Image.LANCZOS)


if __name__ == "__main__":
    for p in PERSONAS.values():
        avatar(p).save(f"app/static/avatars/{p.key}.png", optimize=True)
        print("saved", p.key)
