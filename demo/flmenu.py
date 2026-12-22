"""Draws C:\\demo\\menus.json the way FL Studio's add-plugin menu does (sizes and colours sampled from a real one)."""
import json, os, sys
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import flkit as F
from PIL import Image, ImageDraw, ImageFont
S, PX = 2, 16
FD = r"C:\Windows\Fonts"
M = F.Metrics("Segoe UI", PX)
names = ["segoeui.ttf"] + F.FL_FALLBACK_FILES
fonts = [ImageFont.truetype(os.path.join(FD, n), PX * S) for n in names]
bold = ImageFont.truetype(os.path.join(FD, "seguisb.ttf"), PX * S); ital = ImageFont.truetype(os.path.join(FD, "segoeuii.ttf"), 13 * S)
head = ImageFont.truetype(os.path.join(FD, "segoeui.ttf"), 14 * S)
BG, BAR, HOT, INK, DIM, GREY = (46,) * 3, (77,) * 3, (97,) * 3, (238, 224, 252), (173, 165, 190), (145,) * 3
menus = {tuple(d): r for d, r in json.load(open(r"C:\demo\menus.json"))["Effects"]}
rows = [("more",), ("db",), ("sep",)]
for lab, isf in menus[()]:
    if not isf: rows.append(("item", lab, False)); continue
    rows.append(("head", lab.replace("&", "")))                      # FL drops the "&"
    rows += [("item", l, f) for l, f in menus[(lab,)]]
rows += [("sep",), ("radio", "Categories", 1), ("radio", "Simple", 0), ("radio", "Tree", 0)]
H = {"item": 25, "more": 25, "db": 25, "radio": 25, "head": 22, "sep": 9}
def textw(l): return sum(M.w(c) for c in l) * PX
n1 = next(i for i, r in enumerate(rows) if r[0] == "head")
colh = sum(H[r[0]] for r in rows[:n1]) + 4
cols, y = [[]], 0
for r in rows:
    if y + H[r[0]] > colh: cols.append([]); y = 0
    cols[-1].append(r); y += H[r[0]]
W = [int(max([textw(r[1]) + (58 if r[0] == "item" and r[2] else 34) for r in c if r[0] in ("item", "head")] + [0])) + 24 for c in cols]
W[0] = max(W[0], 262)
im = Image.new("RGB", ((sum(W) + len(W) - 1) * S, (colh + 2) * S), BG); d = ImageDraw.Draw(im)
def draw(x, base, s):
    for c in s:                                                      # each glyph from the font FL would use
        for f, t in zip(fonts, M.fonts):
            if t.width(c) is not None: d.text((x * S, base * S), c, font=f, fill=INK, anchor="ls"); break
        x += M.pxw(c)
def run(x, base, s):
    m = F.LEAD.match(s)
    if m:
        draw(x, base, m.group(1)); x += M.pxw(m.group()); s = s[m.end():]
    if s.startswith("· "): draw(x, base, "·"); x += M.pxw("· "); s = s[2:]
    d.text((x * S, base * S), s, font=fonts[0], fill=INK, anchor="ls")
    return x
x0, starts = 0, []
for ci, c in enumerate(cols):
    y, w, ix = 1, W[ci], x0 + (20 if ci == 0 else 26)
    if ci: d.rectangle([(x0 - 1) * S, 0, x0 * S - 1, im.height], fill=(1, 1, 1))
    for r in c:
        h, base = H[r[0]], y + 18
        if r[0] == "sep": d.rectangle([x0 * S, (y + 4) * S, (x0 + w - 3) * S, (y + 5) * S - 1], fill=BAR)
        elif r[0] == "more": d.text((ix * S, base * S), "More plugins...", font=bold, fill=INK, anchor="ls")
        elif r[0] == "db":
            draw(ix, base, "Plugin database"); d.text(((x0 + w - 22) * S, base * S), "Shift+F8", font=ital, fill=DIM, anchor="rs")
        elif r[0] == "head":
            d.rectangle([(x0 + (2 if ci else 0)) * S, y * S, (x0 + w - 2) * S - 1, (y + h) * S - 1], fill=BAR)
            d.text(((ix - 20) * S, (y + 16) * S), r[1], font=head, fill=GREY, anchor="ls")
        elif r[0] == "radio":
            cx, cy = (ix - 13) * S, (y + 13) * S; d.ellipse([cx - 6 * S, cy - 6 * S, cx + 6 * S, cy + 6 * S], outline=(105,) * 3, width=S)
            if r[2]: d.ellipse([cx - 3 * S, cy - 3 * S, cx + 3 * S, cy + 3 * S], fill=INK)
            draw(ix, base, r[1])
        else:
            if r[1].startswith("D"): d.rectangle([x0 * S, y * S, (x0 + w - 3) * S, (y + h) * S - 1], fill=HOT)
            starts.append((ci == 0 or r[1][0].isalnum(), run(ix, base, r[1]) - ix))
            if r[2]:
                ax, ay = (x0 + w - 16) * S, (y + 13) * S; d.line([(ax, ay - 5 * S), (ax + 5 * S, ay), (ax, ay + 5 * S)], fill=INK, width=int(1.3 * S), joint="curve")
        y += h
    x0 += w + 1
im.save(r"C:\demo\flmenu.png"); print("flmenu", im.size, "columns", [len(c) for c in cols], "name x offsets", sorted(set(starts)))
