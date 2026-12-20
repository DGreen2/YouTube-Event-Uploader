"""Draws assets/icon.png and assets/icon.ico (an original design: a video screen with a play button and an
upload arrow). Run with the project's Python:  .venv\\Scripts\\python.exe assets\\make_icon.py"""
import os

from PIL import Image, ImageDraw

S = 1024  # drawn large, then scaled down
here = os.path.dirname(os.path.abspath(__file__))

# background: rounded square with a blue -> teal diagonal gradient
bg = Image.new("RGBA", (S, S))
px = bg.load()
c1, c2 = (27, 58, 138), (14, 165, 165)
for y in range(S):
    for x in range(S):
        t = (x + y) / (2 * S - 2)
        px[x, y] = tuple(int(c1[i] + (c2[i] - c1[i]) * t) for i in range(3)) + (255,)
mask = Image.new("L", (S, S), 0)
ImageDraw.Draw(mask).rounded_rectangle((0, 0, S - 1, S - 1), radius=int(S * 0.22), fill=255)
img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
img.paste(bg, (0, 0), mask)

d = ImageDraw.Draw(img)
# video screen
d.rounded_rectangle((150, 200, 874, 700), radius=70, fill=(255, 255, 255, 255))
d.rounded_rectangle((200, 250, 824, 650), radius=40, fill=(20, 40, 100, 255))
# play triangle
d.polygon([(430, 330), (430, 570), (640, 450)], fill=(255, 255, 255, 255))
# upload arrow underneath
cx = S // 2
d.polygon([(cx, 740), (cx - 150, 880), (cx - 60, 880), (cx - 60, 960), (cx + 60, 960), (cx + 60, 880), (cx + 150, 880)],
          fill=(255, 176, 32, 255))

img.resize((256, 256), Image.LANCZOS).save(os.path.join(here, "icon.png"))
img.save(os.path.join(here, "icon.ico"), sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
print("wrote icon.png and icon.ico")
