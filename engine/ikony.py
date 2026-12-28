#!/usr/bin/env python3
"""Rysuje ikony aplikacji: <id>/icon-*.png (numer szkoły) oraz ikony panelu i strony startowej."""
import json
import sys
from pathlib import Path
from PIL import Image, ImageDraw, ImageFont

ROOT = Path(__file__).resolve().parent.parent
FONT = sys.argv[1] if len(sys.argv) > 1 else "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"


def icon(path, size, big, small, bg, bar):
    im = Image.new("RGB", (size, size), bg)
    d = ImageDraw.Draw(im)
    if bar:
        d.rectangle([0, 0, size, int(size * 0.075)], fill=bar)
    fs = int(size * (0.30 if len(big) <= 4 else 0.24))
    f = ImageFont.truetype(FONT, fs)
    while d.textlength(big, font=f) > size * 0.8:
        fs -= 2
        f = ImageFont.truetype(FONT, fs)
    w = d.textlength(big, font=f)
    d.text(((size - w) / 2, size * 0.47), big, font=f, fill="#ffffff", anchor="ls")
    f2 = ImageFont.truetype(FONT, int(size * 0.11))
    w2 = d.textlength(small, font=f2)
    d.text(((size - w2) / 2, size * 0.76), small, font=f2, fill="#ffffff" if not bar else "#bbbbbb", anchor="ls")
    im.save(path)


for s in json.loads((ROOT / "szkoly.json").read_text(encoding="utf-8")):
    f = ROOT / s["id"]
    f.mkdir(exist_ok=True)
    for n in (192, 512):
        icon(f / f"icon-{n}.png", n, s["rzym"], "plan", "#141414", "#e4002b")
    icon(f / "apple-touch-icon.png", 180, s["rzym"], "plan", "#141414", "#e4002b")
for n in (192, 512):
    icon(ROOT / f"admin-icon-{n}.png", n, "PLANY", "zgłoszenia", "#e4002b", None)
    icon(ROOT / f"icon-{n}.png", n, "LO", "plany", "#141414", "#e4002b")
icon(ROOT / "admin-apple-touch-icon.png", 180, "PLANY", "zgłoszenia", "#e4002b", None)
icon(ROOT / "apple-touch-icon.png", 180, "LO", "plany", "#141414", "#e4002b")
