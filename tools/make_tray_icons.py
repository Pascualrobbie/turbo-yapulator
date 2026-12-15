"""Tray icons for each state: the app icon in different colours."""
import math, sys, cairocffi as cairo
STATES = {"idle": ("#8b5cff", "#3b82f6"), "listening": ("#ff4d6d", "#e11d48"),
          "working": ("#fbbf24", "#f59e0b"), "paused": ("#9ca3af", "#6b7280")}

def hexrgb(h): return tuple(int(h[i:i + 2], 16) / 255 for i in (1, 3, 5))

def draw(size, c1, c2, path):
    s = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size); c = cairo.Context(s); u = size / 256
    r, m = 58 * u, 6 * u; x0, y0, x1, y1 = m, m, size - m, size - m
    c.new_sub_path()
    c.arc(x1 - r, y0 + r, r, -math.pi / 2, 0); c.arc(x1 - r, y1 - r, r, 0, math.pi / 2)
    c.arc(x0 + r, y1 - r, r, math.pi / 2, math.pi); c.arc(x0 + r, y0 + r, r, math.pi, 1.5 * math.pi)
    c.close_path()
    g = cairo.LinearGradient(0, 0, size, size)
    g.add_color_stop_rgb(0, *hexrgb(c1)); g.add_color_stop_rgb(1, *hexrgb(c2)); c.set_source(g); c.fill()
    c.set_source_rgb(1, 1, 1); cx, top, bot, hw = 128 * u, 50 * u, 148 * u, 34 * u   # chunkier mic for 16px
    c.new_sub_path(); c.arc(cx, top + hw, hw, math.pi, 2 * math.pi); c.arc(cx, bot - hw, hw, 0, math.pi)
    c.close_path(); c.fill()
    c.set_line_width(20 * u); c.set_line_cap(cairo.LINE_CAP_ROUND)
    c.arc(cx, 116 * u, 58 * u, 0.0, math.pi); c.stroke()
    c.move_to(cx, 174 * u); c.line_to(cx, 206 * u); c.stroke()
    s.write_to_png(path)

for state, (a, b) in STATES.items():
    draw(64, a, b, f"{sys.argv[1]}/tray_{state}.png")
