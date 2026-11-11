#!/usr/bin/env python3
"""Make the Cartridge Store icon and the per-language screenshots.

  assets/store/icon.png               64x64, composed from the game's own sprite
                                      and texture data (tools/build_assets.py)
  assets/store/screenshot-<lang>.png  320x200 real gameplay frame rendered by
                                      the host build of the cartridge code

The host framebuffer is pixel-identical to the cartridge strips, so run
`tests/run_tests.sh shots` first. Images are palettised because the Store
trailer counts towards the 128 KiB package limit. No concept art is used.
"""
from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import build_assets as ba  # noqa: E402
import g2007_ids as ids  # noqa: E402


def icon() -> Image.Image:
    """Tuff arch with LampMan, from the same material ramp, texture pattern and
    sprite art that tools/build_assets.py compiles into the cartridge."""
    rough = ba.patterns()["ROUGH"]
    tuf = [tuple(int(v + 0.5) for v in c) for c in ba.ramp_colours(dict(ids.MATERIALS)["TUF"])]
    img = Image.new("RGB", (64, 64), (0, 0, 0))
    # Tuff arch: textured frame with a dark tunnel mouth.
    for y in range(64):
        for x in range(64):
            dx, dy = (x - 32) / 22.0, (y - 40) / 30.0
            inside = (dx * dx + dy * dy < 1.0 and y < 40) or (abs(x - 32) < 22 and y >= 40)
            if not inside:
                lum = rough[y % len(rough)][x % len(rough[0])]
                shade = max(1, min(15, lum * (12 - abs(x - 32) // 6) // 12))
                img.putpixel((x, y), tuf[shade])
    # LampMan in the dark, holding his lamp: the first frame of his sprite.
    infos, pixels, pals = ba.build_sprites(ba.Palette())
    k = ids.SPRITES.index("LAMPMAN")
    info, pal = infos[k], pals[k]
    w, h = info["w"], info["h"]
    scale = max(1, min(40 // w, 34 // h)) if w <= 40 and h <= 34 else 1
    sprite = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    for y in range(h):
        for x in range(w):
            b = pixels[info["off"] + (y * w + x) // 2]
            v = (b >> 4) if x % 2 == 0 else (b & 15)
            if v:
                sprite.putpixel((x, y), tuple(pal[v - 1]) + (255,))
    if w > 40 or h > 34:
        f = min(40 / w, 34 / h)
        sprite = sprite.resize((max(1, int(w * f)), max(1, int(h * f))), Image.NEAREST)
    elif scale > 1:
        sprite = sprite.resize((w * scale, h * scale), Image.NEAREST)
    img.paste(sprite, (32 - sprite.width // 2, 64 - sprite.height), sprite)
    return img


def main() -> int:
    out = ROOT / "assets/store"
    out.mkdir(parents=True, exist_ok=True)
    icon().quantize(colors=32).save(out / "icon.png", optimize=True)
    for lang in sorted(p.stem for p in (ROOT / "lang").glob("*.json")):
        shot = ROOT / "build/shots" / lang / "store_screenshot.png"
        if not shot.exists():
            raise SystemExit(f"{shot} missing: run tests/run_tests.sh shots first")
        frame = Image.open(shot).convert("RGB")
        frame.quantize(colors=48, dither=Image.Dither.NONE).save(out / f"screenshot-{lang}.png", optimize=True)
    for f in sorted(out.glob("*.png")):
        print(f"{f.relative_to(ROOT)}: {f.stat().st_size} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
