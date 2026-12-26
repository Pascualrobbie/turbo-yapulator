"""Draw the app icon: violet-to-blue rounded square with a white microphone."""
import math, sys, cairocffi as cairo

def draw(size, path, mac=False):
    """mac=True: macOS icon proportions (the square sits inside a margin, like other Mac icons)."""
    s = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
    c = cairo.Context(s)
    if mac:                     # Apple's grid: 824 of 1024 px, centred
        c.translate(size * 100 / 1024, size * 100 / 1024)
        c.scale(824 / 1024, 824 / 1024)
    u = size / 256.0
    # rounded square
    r, m = (46 if mac else 58) * u, (0 if mac else 8) * u
    x0, y0, x1, y1 = m, m, size - m, size - m
    c.new_sub_path()
    c.arc(x1 - r, y0 + r, r, -math.pi / 2, 0); c.arc(x1 - r, y1 - r, r, 0, math.pi / 2)
    c.arc(x0 + r, y1 - r, r, math.pi / 2, math.pi); c.arc(x0 + r, y0 + r, r, math.pi, 1.5 * math.pi)
    c.close_path()
    g = cairo.LinearGradient(0, 0, size, size)
    g.add_color_stop_rgb(0, 0x8b / 255, 0x5c / 255, 0xff / 255)
    g.add_color_stop_rgb(1, 0x3b / 255, 0x82 / 255, 0xf6 / 255)
    c.set_source(g); c.fill_preserve()
    hl = cairo.LinearGradient(0, 0, 0, size)          # soft top highlight
    hl.add_color_stop_rgba(0, 1, 1, 1, 0.18); hl.add_color_stop_rgba(0.5, 1, 1, 1, 0)
    c.set_source(hl); c.fill()
    # microphone
    c.set_source_rgb(1, 1, 1)
    w = max(2.0, 15 * u) if size >= 32 else max(1.6, 18 * u)
    cx, top, bot, hw = 128 * u, 54 * u, 146 * u, 30 * u   # capsule
    c.new_sub_path()
    c.arc(cx, top + hw, hw, math.pi, 2 * math.pi)
    c.arc(cx, bot - hw, hw, 0, math.pi)
    c.close_path(); c.fill()
    c.set_line_width(w); c.set_line_cap(cairo.LINE_CAP_ROUND)
    c.arc(cx, 118 * u, 52 * u, 0.0, math.pi)                # holder
    c.stroke()
    c.move_to(cx, 170 * u); c.line_to(cx, 198 * u); c.stroke()  # stem
    c.move_to(cx - 30 * u, 200 * u); c.line_to(cx + 30 * u, 200 * u); c.stroke()  # base
    s.write_to_png(path)

if __name__ == "__main__":
    out = sys.argv[1]
    for n in (16, 20, 24, 32, 40, 48, 64, 128, 256):
        draw(n, f"{out}/icon_{n}.png")
