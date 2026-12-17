"""Turn raw UI screenshots (tests/preview_ui.py output) into the README images."""
import os, sys
from PIL import Image, ImageDraw, ImageFilter, ImageFont

SRC, OUT = sys.argv[1], sys.argv[2]
APP = os.path.join(os.path.dirname(__file__), "..", "app")

def window(name, scale=1.0, radius=14):
    im = Image.open(name if os.path.isabs(name) else os.path.join(SRC, name)).convert("RGBA")
    if scale != 1.0:
        im = im.resize((int(im.width * scale), int(im.height * scale)), Image.LANCZOS)
    mask = Image.new("L", im.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, im.width - 1, im.height - 1], int(radius * scale), fill=255)
    im.putalpha(mask)
    return im

def paste_with_shadow(canvas, im, xy, blur=18, offset=10, alpha=150):
    sh = Image.new("RGBA", (im.width + blur * 4, im.height + blur * 4), (0, 0, 0, 0))
    m = Image.new("L", im.size, 0); m.paste(im.split()[3])
    shadow_layer = Image.new("RGBA", im.size, (0, 0, 0, alpha)); shadow_layer.putalpha(m.point(lambda v: v * alpha // 255))
    sh.paste(shadow_layer, (blur * 2, blur * 2), shadow_layer)
    sh = sh.filter(ImageFilter.GaussianBlur(blur))
    canvas.alpha_composite(sh, (xy[0] - blur * 2, xy[1] - blur * 2 + offset))
    canvas.alpha_composite(im, xy)

def gradient(w, h, c1, c2):
    g = Image.new("RGBA", (w, h))
    px = g.load()
    for y in range(h):
        for x in range(w):
            t = (x / w * 0.65 + y / h * 0.35)
            px[x, y] = tuple(int(c1[i] + (c2[i] - c1[i]) * t) for i in range(3)) + (255,)
    return g

def font(size, bold=False):
    for f in (["/usr/share/fonts/opentype/inter/Inter-Bold.otf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"] if bold
              else ["/usr/share/fonts/opentype/inter/Inter-Regular.otf", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"]):
        if os.path.exists(f):
            return ImageFont.truetype(f, size)
    return ImageFont.load_default()

THEMES = sys.argv[3] if len(sys.argv) > 3 else SRC   # tests/preview_themes.py output

def labelled_grid(items, cols, scale, out_name):
    tiles = [window(os.path.join(THEMES, n), scale, radius=12) for n, _ in items]
    tw, th = tiles[0].size
    pad, gap = 30, 22
    rows = (len(tiles) + cols - 1) // cols
    img = Image.new("RGBA", (pad * 2 + cols * tw + (cols - 1) * gap, pad * 2 + rows * (th + 30) + (rows - 1) * gap),
                    (22, 24, 30, 255))
    d = ImageDraw.Draw(img)
    for i, (t, (_, lab)) in enumerate(zip(tiles, items)):
        x = pad + (i % cols) * (tw + gap); y = pad + (i // cols) * (th + 30 + gap)
        paste_with_shadow(img, t, (x, y), blur=8, offset=5, alpha=170)
        d.text((x + tw // 2, y + th + 16), lab, font=font(15, True), fill=(225, 228, 236), anchor="mm")
    img.convert("RGB").save(os.path.join(OUT, out_name))

# ---- hero: three themes on a gradient
W, H = 1280, 580
hero = gradient(W, H, (32, 18, 70), (12, 40, 92))
wins = [window(os.path.join(THEMES, n)) for n in ("00_Modern_home.png", "01_AtomicTerminal_listen.png",
                                                     "11_ComicBook_home.png")]
xs = [140, 460, 780]
for i in (0, 2, 1):                       # middle window on top
    paste_with_shadow(hero, wins[i], (xs[i], 90 if i != 1 else 60), alpha=170 if i == 1 else 140)
hero.convert("RGB").save(os.path.join(OUT, "hero.png"), optimize=False)

# ---- every theme, and every Atomic Terminal colour
shots = sorted(f for f in os.listdir(THEMES) if f[:2].isdigit() and f.endswith("_home.png"))
names = ["Modern", "Atomic Terminal", "Arcade", "Mission Control", "Typewriter", "Encabulator", "Synthwave",
         "Redline", "Pocket LCD", "Beige Box", "Top Secret", "Comic Book", "Wizard's Scroll", "Sonar", "Blueprint"]
labelled_grid(list(zip(shots, names)), 5, 0.5, "themes.png")
at = sorted(f for f in os.listdir(THEMES) if f.startswith("at_") and f[3].isdigit())
labelled_grid([(f, f[5:-4]) for f in at], 7, 0.5, "atomic-colors.png")
pad, gap = 36, 26

# ---- tabs: settings, help, paused
tabs_src = [("2_settings_gpu.png", "Settings"), ("3_help_daylight.png", "Help"), ("5_paused_lava.png", "Paused (from the tray)")]
tiles = [window(n, 0.8) for n, _ in tabs_src]
tw, th = tiles[0].size
tabs = Image.new("RGBA", (pad * 2 + 3 * tw + 2 * gap, pad * 2 + th + 34), (22, 24, 30, 255))
d = ImageDraw.Draw(tabs)
for i, (t, (_, lab)) in enumerate(zip(tiles, tabs_src)):
    x = pad + i * (tw + gap)
    paste_with_shadow(tabs, t, (x, pad), blur=10, offset=6, alpha=170)
    d.text((x + tw // 2, pad + th + 18), lab, font=font(17, True), fill=(225, 228, 236), anchor="mm")
tabs.convert("RGB").save(os.path.join(OUT, "tabs.png"))

# ---- tray icon states
states = [("idle", "Ready"), ("listening", "Listening"), ("working", "Writing"), ("paused", "Paused")]
tray = Image.new("RGBA", (4 * 150 + 40, 170), (22, 24, 30, 255))
d = ImageDraw.Draw(tray)
for i, (k, lab) in enumerate(states):
    ic = Image.open(os.path.join(APP, f"tray_{k}.png")).convert("RGBA").resize((72, 72), Image.LANCZOS)
    x = 20 + i * 150 + 39
    tray.alpha_composite(ic, (x, 28))
    d.text((x + 36, 130), lab, font=font(17, True), fill=(225, 228, 236), anchor="mm")
tray.convert("RGB").save(os.path.join(OUT, "tray-icons.png"))
print("ok", sorted(os.listdir(OUT)))
