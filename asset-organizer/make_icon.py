"""앱 아이콘(app.ico)을 만든다: 파랑→보라 유리 구슬 위에 흰 격자."""
from PIL import Image, ImageDraw, ImageFilter
S = 512
img = Image.new('RGBA', (S, S), (0, 0, 0, 0))
grad = Image.new('RGBA', (S, S))
gd = ImageDraw.Draw(grad)
for y in range(S):
    t = y / S
    c = (int(72 + (94 - 72) * t), int(163 + (92 - 163) * t), int(255 + (230 - 255) * t), 255)
    gd.line([(0, y), (S, y)], fill=c)
mask = Image.new('L', (S, S), 0)
ImageDraw.Draw(mask).rounded_rectangle((24, 24, S - 24, S - 24), radius=120, fill=255)
img.paste(grad, (0, 0), mask)
gloss = Image.new('RGBA', (S, S), (0, 0, 0, 0))
ImageDraw.Draw(gloss).ellipse((-60, -260, S + 60, 250), fill=(255, 255, 255, 70))
gm = Image.new('L', (S, S), 0); gm.paste(mask)
img = Image.alpha_composite(img, Image.composite(gloss, Image.new('RGBA', (S, S)), gm))
d = ImageDraw.Draw(img)
d.rounded_rectangle((24, 24, S - 24, S - 24), radius=120, outline=(255, 255, 255, 140), width=6)
cell, gap, x0, y0 = 104, 28, 118, 118
for r in range(2):
    for c in range(2):
        x, y = x0 + c * (cell + gap), y0 + r * (cell + gap)
        a = 245 if (r, c) != (1, 1) else 120
        d.rounded_rectangle((x, y, x + cell, y + cell), radius=26, fill=(255, 255, 255, a))
img.save('app.ico', sizes=[(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)])
print('app.ico ok')
