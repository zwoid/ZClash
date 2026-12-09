import ctypes
import math
import sys
from ctypes import wintypes
from functools import lru_cache

import numpy as np
from PIL import Image, ImageDraw, ImageFilter, ImageFont

SS = 2
STEP_RGB = [(255, 211, 77), (255, 160, 92), (255, 122, 138)]
STATE_RGB = {"ACTIVE": (64, 224, 128), "PLACING": (64, 224, 128), "DRY-RUN": (72, 210, 255),
             "PAUSED": (255, 99, 99), "WAITING": (255, 221, 87), "ERROR": (255, 99, 99)}
PLACED_RGB, DRY_RGB = (64, 224, 128), (72, 210, 255)
INK, WHITE, MUTED, SOFT = (16, 18, 24), (255, 255, 255), (168, 176, 190), (216, 221, 229)
FONT_DIR = "C:/Windows/Fonts/"
KEY_NAME = "F8"
WIDTH = 1.0
PLACED_LABEL = True
LABELS = True
OPACITY = 1.0
ACTION_S = 1.1
STYLE = "legacy"
STYLES = ("legacy", "glow", "comet", "minimal")
PANEL = INK
ACCENT = (64, 224, 128)
PLACED = [PLACED_RGB]


def set_theme(panel=None, accent=None):
    global PANEL, ACCENT
    if panel:
        PANEL = tuple(panel)
    if accent:
        ACCENT = tuple(accent)
        STATE_RGB["ACTIVE"] = STATE_RGB["PLACING"] = ACCENT


@lru_cache(maxsize=64)
def font(px, bold=True):
    for name in (("seguisb.ttf", "segoeuib.ttf") if bold else ()) + ("segoeui.ttf", "arial.ttf"):
        try:
            return ImageFont.truetype(FONT_DIR + name, px)
        except OSError:
            continue
    return ImageFont.load_default(px)


def text_width(text, px, bold=True):
    return font(round(px * SS), bold).getlength(text) / SS


def fit(text, px, bold, room):
    if text_width(text, px, bold) <= room:
        return text
    while len(text) > 1 and text_width(text + "…", px, bold) > room:
        text = text[:-1]
    return text.rstrip() + "…"


class Painter:

    def __init__(self, w, h, img=None):
        self.w, self.h = int(w), int(h)
        self.img = img if img is not None else Image.new("RGBA", (self.w, self.h), (0, 0, 0, 0))

    def stamp(self, box, draw, rgb, alpha=1.0, blur=0.0, shade=None):
        if alpha <= 0.004:
            return
        pad = int(blur * 3) + 2
        x0, y0 = max(0, math.floor(box[0]) - pad), max(0, math.floor(box[1]) - pad)
        x1, y1 = min(self.w, math.ceil(box[2]) + pad), min(self.h, math.ceil(box[3]) + pad)
        if x1 <= x0 or y1 <= y0:
            return
        mask = Image.new("L", ((x1 - x0) * SS, (y1 - y0) * SS), 0)
        draw(ImageDraw.Draw(mask), lambda x, y: ((x - x0) * SS, (y - y0) * SS))
        mask = mask.reduce(SS)
        if blur:
            mask = mask.filter(ImageFilter.GaussianBlur(blur))
        if shade is not None:
            a = np.asarray(mask, dtype=np.float32) * alpha
            a *= shade(np.arange(x0, x1, dtype=np.float32)[None, :], np.arange(y0, y1, dtype=np.float32)[:, None])
            mask = Image.fromarray(a.clip(0, 255).astype(np.uint8), "L")
        elif alpha < 1:
            mask = mask.point(lambda v: v * alpha)
        layer = Image.new("RGBA", mask.size, tuple(rgb) + (0,))
        layer.putalpha(mask)
        self.img.alpha_composite(layer, (x0, y0))

    @staticmethod
    def _box(points, grow=0.0):
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        return min(xs) - grow, min(ys) - grow, max(xs) + grow, max(ys) + grow

    def polygon(self, points, rgb, alpha=1.0, blur=0.0):
        self.stamp(self._box(points), lambda d, t: d.polygon([t(*p) for p in points], fill=255), rgb, alpha, blur)

    def lines(self, runs, width, rgb, alpha=1.0, blur=0.0, shade=None):
        r = width * SS / 2

        def draw(d, t):
            for run in runs:
                pts = [t(*p) for p in run]
                d.line(pts, fill=255, width=max(1, round(width * SS)), joint="curve")
                for x, y in (pts[0], pts[-1]):
                    d.ellipse((x - r, y - r, x + r, y + r), fill=255)

        self.stamp(self._box([p for run in runs for p in run], width), draw, rgb, alpha, blur, shade)

    def outline(self, points, width, rgb, alpha=1.0, blur=0.0):
        self.lines([list(points) + [points[0], points[1]]], width, rgb, alpha, blur)

    def disc(self, x, y, r, rgb, alpha=1.0, blur=0.0):
        self.stamp((x - r, y - r, x + r, y + r), lambda d, t: d.ellipse(t(x - r, y - r) + t(x + r, y + r), fill=255),
                   rgb, alpha, blur)

    def ring(self, x, y, r, width, rgb, alpha=1.0, blur=0.0):
        self.stamp((x - r, y - r, x + r, y + r),
                   lambda d, t: d.ellipse(t(x - r, y - r) + t(x + r, y + r), outline=255,
                                          width=max(1, round(width * SS))), rgb, alpha, blur)

    def rrect(self, x0, y0, x1, y1, radius, rgb, alpha=1.0, blur=0.0, width=0):
        def draw(d, t):
            kw = {"outline": 255, "width": max(1, round(width * SS))} if width else {"fill": 255}
            d.rounded_rectangle(t(x0, y0) + t(x1, y1), radius=radius * SS, **kw)

        self.stamp((x0, y0, x1, y1), draw, rgb, alpha, blur)

    def text(self, x, y, text, px, rgb, alpha=1.0, bold=True, anchor="lm"):
        f = font(round(px * SS), bold)
        wide = f.getlength(text) / SS
        left = x - (wide if anchor[0] == "r" else wide / 2 if anchor[0] == "m" else 0)
        self.stamp((left - 2, y - px, left + wide + 2, y + px),
                   lambda d, t: d.text(t(x, y), text, fill=255, font=f, anchor=anchor), rgb, alpha)

    def pill(self, x, y, h, parts, alpha=1.0, dot=None, badge=None, back=0.80):
        u = h / 24
        wide = self.pill_width(h, parts, dot, badge)
        self.rrect(x, y - h / 2 + 2 * u, x + wide, y + h / 2 + 2 * u, h / 2, (0, 0, 0), 0.38 * alpha, blur=4 * u)
        self.rrect(x, y - h / 2, x + wide, y + h / 2, h / 2, PANEL, back * alpha)
        self.rrect(x, y - h / 2, x + wide, y + h / 2, h / 2, WHITE, 0.10 * alpha, width=1)
        cx = x + 10 * u
        if badge:
            r = h / 2 - 3 * u
            self.disc(x + 3 * u + r, y, r, badge[1], alpha)
            self.text(x + 3 * u + r, y - 0.5 * u, badge[0], 12.5 * u, INK, alpha, anchor="mm")
            cx = x + 3 * u + 2 * r + 6 * u
        if dot:
            self.disc(cx + 4 * u, y, 7 * u, dot, 0.35 * alpha, blur=3 * u)
            self.disc(cx + 4 * u, y, 4 * u, dot, alpha)
            cx += 14 * u
        for text, px, rgb, bold in parts:
            self.text(cx, y - 0.5 * u, text, px, rgb, alpha, bold)
            cx += text_width(text, px, bold)
        return wide

    @staticmethod
    def pill_width(h, parts, dot=None, badge=None):
        u = h / 24
        wide = 10 * u + sum(text_width(t, px, b) for t, px, _, b in parts) + 11 * u
        if badge:
            wide += 2 * (h / 2 - 3 * u) - 1 * u
        if dot:
            wide += 14 * u
        return wide

def _curve(a, b, bow=0.10, n=28):
    dx, dy = b[0] - a[0], b[1] - a[1]
    side = 1 if dx >= 0 else -1
    cx, cy = (a[0] + b[0]) / 2 + side * dy * bow, (a[1] + b[1]) / 2 - side * dx * bow
    return [((1 - t) ** 2 * a[0] + 2 * t * (1 - t) * cx + t * t * b[0],
             (1 - t) ** 2 * a[1] + 2 * t * (1 - t) * cy + t * t * b[1]) for t in (i / n for i in range(n + 1))]


def _trim(points, cut):
    out = list(points)
    while len(out) > 2 and cut > 0:
        (x0, y0), (x1, y1) = out[-2], out[-1]
        seg = math.hypot(x1 - x0, y1 - y0)
        if seg > cut:
            f = (seg - cut) / seg
            out[-1] = (x0 + (x1 - x0) * f, y0 + (y1 - y0) * f)
            break
        cut -= seg
        out.pop()
    return out


def _dashes(points, dash, gap):
    runs, run, left, on = [], [points[0]], dash, True
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        seg, at = math.hypot(x1 - x0, y1 - y0), 0.0
        while seg - at > left:
            at += left
            p = (x0 + (x1 - x0) * at / seg, y0 + (y1 - y0) * at / seg)
            if on:
                runs.append(run + [p])
            run, on, left = [p], not on, (gap if on else dash)
        left -= seg - at
        if on:
            run.append((x1, y1))
    if on and len(run) > 1:
        runs.append(run)
    return runs


def _fade(a, b, low):
    dx, dy = b[0] - a[0], b[1] - a[1]
    length2 = max(1e-6, dx * dx + dy * dy)
    return lambda xs, ys: low + (1 - low) * (((xs - a[0]) * dx + (ys - a[1]) * dy) / length2).clip(0, 1)


def _arrow(p, tip, back, size, rgb, alpha):
    ang = math.atan2(tip[1] - back[1], tip[0] - back[0])
    left = (tip[0] - size * math.cos(ang - 0.48), tip[1] - size * math.sin(ang - 0.48))
    right = (tip[0] - size * math.cos(ang + 0.48), tip[1] - size * math.sin(ang + 0.48))
    notch = (tip[0] - size * 0.62 * math.cos(ang), tip[1] - size * 0.62 * math.sin(ang))
    p.polygon([tip, left, notch, right], rgb, alpha)


def style():
    return (tuple(map(tuple, STEP_RGB)), WIDTH, LABELS, PLACED_LABEL, OPACITY, KEY_NAME, STYLE, PANEL, ACCENT, tuple(PLACED[0]))


def _step(p, st, u):
    k = st["k"]
    first = k == 0
    rgb = STEP_RGB[min(k, 2)]
    quad, a, b = st["quad"], st["from"], st["to"]
    half = sum(math.hypot(x - b[0], y - b[1]) for x, y in quad) / 4 * 0.72
    way = _trim(_curve(a, b), half + 3 * u)
    width = (3.2 if first else 2.2) * u * WIDTH
    runs = [way[:-1] or way] if first else _dashes(way[:-1] or way, 9 * u, 7 * u)
    shade = _fade(a, b, 0.18 if first else 0.12)
    p.lines([[(x, y + 1.5 * u) for x, y in run] for run in runs], width + 1.5 * u, (0, 0, 0), 0.30, blur=2.5 * u,
            shade=shade)
    p.lines(runs, width, rgb, 1.0 if first else 0.80, shade=shade)
    _arrow(p, way[-1], way[-3] if len(way) > 2 else a, (11 if first else 9) * u, rgb, 1.0 if first else 0.85)
    p.ring(a[0], a[1], 9 * u, 1.6 * u, rgb, 0.55 if first else 0.35)
    if first:
        p.outline(quad, 3 * u * WIDTH, rgb, 0.55, blur=5 * u)
    p.polygon(quad, rgb, 0.24 if first else 0.13)
    p.outline(quad, (2.2 if first else 1.6) * u * WIDTH, rgb, 0.97 if first else 0.72)
    p.disc(b[0], b[1], 2.6 * u, rgb, 0.95 if first else 0.7)
    if not LABELS or (PLACED_LABEL and st.get("quiet")):
        return
    h = 24 * u
    parts = [(st["card"], 12.5 * u, WHITE if first else SOFT, True)]
    if st.get("wait"):
        parts.append((f"  in {st['wait']:.0f}s", 11.5 * u, MUTED, False))
    wide = p.pill_width(h, parts, badge=(str(k + 1), rgb))
    x = min(max(4, b[0] - wide / 2), p.w - wide - 4)
    y = max(h / 2 + 4, min(q[1] for q in quad) - 9 * u - h / 2)
    p.pill(x, y, h, parts, badge=(str(k + 1), rgb), back=0.84 if first else 0.70)


DIG_FOE_RGB, DIG_OWN_RGB = (255, 99, 99), (111, 184, 255)


def _dig(p, d, u):
    rgb = DIG_FOE_RGB if d.get("foe", True) else DIG_OWN_RGB
    sure = d.get("exact")
    quad, b = d["quad"], d["at"]
    p.outline(quad, 3 * u, rgb, 0.5 if sure else 0.25, blur=5 * u)
    p.polygon(quad, rgb, 0.26 if sure else 0.12)
    p.outline(quad, 2.2 * u, rgb, 0.97 if sure else 0.6)
    p.ring(b[0], b[1], 7 * u, 1.8 * u, rgb, 0.9 if sure else 0.55)
    if not LABELS:
        return
    h = 22 * u
    parts = [(d["label"], 12 * u, WHITE if sure else SOFT, True)]
    wide = p.pill_width(h, parts)
    x = min(max(4, b[0] - wide / 2), p.w - wide - 4)
    y = max(h / 2 + 4, min(q[1] for q in quad) - 8 * u - h / 2)
    p.pill(x, y, h, parts, dot=rgb, back=0.84 if sure else 0.66)


def _action(p, act, u):
    t = min(1.0, max(0.0, act["age"] / ACTION_S))
    ease = 1 - (1 - t) ** 3
    rgb = DRY_RGB if act["dry"] else PLACED[0]
    a, b = act["from"], act["to"]
    gone = 1 - t
    p.lines(_dashes(_curve(a, b, bow=0.0, n=20), 7 * u, 6 * u), 2.2 * u, rgb, 0.75 * gone)
    p.ring(a[0], a[1], 13 * u, 2 * u, rgb, 0.8 * gone)
    p.ring(b[0], b[1], (9 + 24 * ease) * u, 2.4 * u, rgb, gone)
    p.ring(b[0], b[1], (9 + 24 * ease) * u, 4 * u, rgb, 0.45 * gone, blur=4 * u)
    p.disc(b[0], b[1], 6 * u, rgb, min(1.0, gone * 1.6))
    if not PLACED_LABEL:
        return
    h = 22 * u
    parts = [("DRY RUN  " if act["dry"] else "PLACED  ", 10.5 * u, rgb, True), (act["card"], 12 * u, WHITE, True)]
    wide = p.pill_width(h, parts)
    x = min(max(4, b[0] - wide / 2), p.w - wide - 4)
    p.pill(x, max(h / 2 + 4, b[1] - 30 * u), h, parts, alpha=min(1.0, gone * 2.5))


def _status(p, st, u):
    rgb = STATE_RGB.get(st["state"], WHITE)
    count = st.get("placements", 0)
    parts = [("AUTO  ", 10.5 * u, MUTED, True), (st["state"], 12.5 * u, WHITE, True),
             (f"   {count} placed", 11 * u, MUTED, False),
             (f"   {KEY_NAME} to pause" if st.get("enabled") else f"   {KEY_NAME} to resume", 11 * u, MUTED, False)]
    h = 26 * u
    p.pill(10 * u, 10 * u + h / 2, h, parts, dot=rgb)
    if st.get("detail") and KEY_NAME + " to " not in st["detail"]:
        h2 = 21 * u
        text = fit(st["detail"], 10.5 * u, False, p.w - 20 * u - 22 * u)
        p.pill(10 * u, 10 * u + h + 5 * u + h2 / 2, h2, [(text, 10.5 * u, SOFT, False)], back=0.62)


def _note(p, note, age, u):
    h = 21 * u
    tail = [(f"   {age}", 10.5 * u, MUTED, False)] if age else []
    room = p.w - 20 * u - 22 * u - sum(text_width(t, px, b) for t, px, _, b in tail)
    parts = [(fit(note, 10.5 * u, False, room), 10.5 * u, SOFT, False)] + tail
    p.pill(10 * u, p.h - 10 * u - h / 2, h, parts, back=0.62)


def _label(p, st, u, rgb):
    if not LABELS or (PLACED_LABEL and st.get("quiet")):
        return
    quad, b, k = st["quad"], st["to"], st["k"]
    h = 24 * u
    parts = [(st["card"], 12.5 * u, WHITE, True)]
    if st.get("wait"):
        parts.append((f"  in {st['wait']:.0f}s", 11.5 * u, MUTED, False))
    wide = p.pill_width(h, parts, dot=rgb)
    x = min(max(4, b[0] - wide / 2), p.w - wide - 4)
    y = max(h / 2 + 4, min(q[1] for q in quad) - 10 * u - h / 2)
    p.pill(x, y, h, parts, dot=rgb, back=0.84)


def _way(st, u):
    quad, a, b = st["quad"], st["from"], st["to"]
    half = sum(math.hypot(x - b[0], y - b[1]) for x, y in quad) / 4 * 0.72
    return _trim(_curve(a, b, n=36), half * 0.55)


def _along(way, f):
    f = min(1.0, max(0.0, f)) * (len(way) - 1)
    i = min(len(way) - 2, int(f))
    t = f - i
    return (way[i][0] + (way[i + 1][0] - way[i][0]) * t, way[i][1] + (way[i + 1][1] - way[i][1]) * t)


def _step_still(p, st, u):
    rgb = STEP_RGB[0]
    quad, a, b = st["quad"], st["from"], st["to"]
    way = _way(st, u)
    if STYLE == "glow":
        out = _fade(b, a, 0.10)
        wd = 3.0 * u * WIDTH
        p.lines([way], wd * 4.2, rgb, 0.22, blur=6 * u, shade=out)
        p.lines([way], wd * 2.0, rgb, 0.38, blur=2.2 * u, shade=out)
        p.lines([way], wd * 0.8, WHITE, 0.85, shade=out)
        p.polygon(quad, rgb, 0.16)
        p.outline(quad, 1.6 * u * WIDTH, rgb, 0.85)
    elif STYLE == "comet":
        dots = [[_along(way, i / 22), _along(way, i / 22 + 0.004)] for i in range(1, 22)]
        p.lines(dots, 2.2 * u * WIDTH, rgb, 0.30)
        p.polygon(quad, rgb, 0.14)
        p.outline(quad, 1.6 * u * WIDTH, rgb, 0.80)
    else:
        p.polygon(quad, rgb, 0.18)
    _label(p, st, u, rgb)


def _step_live(p, st, u, t):
    rgb = STEP_RGB[0]
    quad, a, b = st["quad"], st["from"], st["to"]
    way = _way(st, u)
    beat = 0.5 + 0.5 * math.sin(t * 3.4)
    if STYLE == "glow":
        for shift in (0.0, 0.5):
            f = (t * 0.55 + shift) % 1.0
            x, y = _along(way, f)
            gone = 1.0 - f ** 2
            p.disc(x, y, 8 * u * WIDTH, rgb, 0.45 * gone, blur=4 * u)
            p.disc(x, y, 2.8 * u * WIDTH, WHITE, 0.95 * gone, blur=0.8 * u)
        p.outline(quad, 3.4 * u * WIDTH, rgb, 0.25 + 0.40 * beat, blur=5 * u)
        p.ring(a[0], a[1], (9 + 2 * beat) * u, 1.8 * u, rgb, 0.45 + 0.35 * beat)
    elif STYLE == "comet":
        f = (t * 0.75) % 1.25
        if f < 1.0:
            head = _along(way, f)
            tail = [_along(way, max(0.0, f - 0.26) + (min(f, 0.26)) * i / 8) for i in range(9)]
            p.lines([tail], 3.0 * u * WIDTH, rgb, 0.95, shade=_fade(tail[0], head, 0.0))
            p.disc(head[0], head[1], 9 * u * WIDTH, rgb, 0.50, blur=4 * u)
            p.disc(head[0], head[1], 3.2 * u * WIDTH, WHITE, 1.0, blur=0.8 * u)
        else:
            g = (f - 1.0) / 0.25
            r = sum(math.hypot(x - b[0], y - b[1]) for x, y in quad) / 4
            p.ring(b[0], b[1], r * (0.5 + 1.1 * g), 2.4 * u, rgb, 0.9 * (1 - g))
            p.ring(b[0], b[1], r * (0.5 + 1.1 * g), 5 * u, rgb, 0.4 * (1 - g), blur=4 * u)
        p.ring(a[0], a[1], 9 * u, 1.8 * u, rgb, 0.55)
    else:
        p.outline(quad, 3.2 * u * WIDTH, rgb, 0.15 + 0.35 * beat, blur=4 * u)
        p.outline(quad, 1.8 * u * WIDTH, rgb, 0.55 + 0.42 * beat)
        p.ring(a[0], a[1], (9 + 3 * beat) * u, 1.8 * u, rgb, 0.35 + 0.5 * beat)
        p.disc(b[0], b[1], 2.4 * u, rgb, 0.9)


def _dig_live(p, d, u, t):
    rgb = DIG_FOE_RGB if d.get("foe", True) else DIG_OWN_RGB
    g = (t * 1.1) % 1.0
    p.ring(d["at"][0], d["at"][1], (7 + 16 * g) * u, 2 * u, rgb, 0.8 * (1 - g))


def moves(scene):
    return STYLE != "legacy" and bool(scene.get("steps") or scene.get("digs"))


def render(scene, w, h, base=None, t=0.0):
    u = unit(h)
    img = (base if base is not None else render_base(scene, w, h))
    live = moves(scene)
    ghost = scene.get("ghost")
    if not (scene.get("action") or live or ghost):
        return img
    img = img.copy()
    p = Painter(w, h, img)
    if ghost and ghost.get("steps"):
        g = Painter(w, h)
        if STYLE == "legacy":
            for st in sorted(ghost["steps"], key=lambda s: -s["k"]):
                _step(g, st, u)
        else:
            _step_still(g, ghost["steps"][0], u)
            _step_live(g, ghost["steps"][0], u, t)
        fade = min(1.0, max(0.0, ghost.get("fade", 0.0)))
        g.img.putalpha(g.img.getchannel("A").point(lambda v: int(v * fade)))
        img.alpha_composite(g.img)
    if live:
        for st in (scene.get("steps") or [])[:1]:
            _step_live(p, st, u, t)
        for d in scene.get("digs") or []:
            _dig_live(p, d, u, t)
    if scene.get("action"):
        _action(p, scene["action"], u)
    return img


def render_base(scene, w, h):
    u = unit(h)
    p = Painter(w, h)
    if STYLE == "legacy":
        for st in sorted(scene.get("steps") or [], key=lambda s: -s["k"]):
            _step(p, st, u)
    else:
        for st in (scene.get("steps") or [])[:1]:
            _step_still(p, st, u)
    for d in scene.get("digs") or []:
        _dig(p, d, u)
    if scene.get("status"):
        _status(p, scene["status"], u)
    if scene.get("note"):
        _note(p, scene["note"], scene.get("age"), u)
    return p.img


def unit(h):
    return min(1.9, max(0.8, h / 960))


user32, gdi32, kernel32 = ctypes.windll.user32, ctypes.windll.gdi32, ctypes.windll.kernel32
WS_POPUP = 0x80000000
EX_LAYERED, EX_TRANSPARENT, EX_TOPMOST, EX_TOOLWINDOW, EX_NOACTIVATE = 0x80000, 0x20, 0x8, 0x80, 0x08000000
CLASS_NAME = "ZClashOverlayLayer"


class _WNDCLASS(ctypes.Structure):
    _fields_ = [("style", wintypes.UINT), ("lpfnWndProc", ctypes.c_void_p), ("cbClsExtra", ctypes.c_int),
                ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HANDLE),
                ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HANDLE),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR)]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", wintypes.LONG), ("biHeight", wintypes.LONG),
                ("biPlanes", wintypes.WORD), ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD),
                ("biSizeImage", wintypes.DWORD), ("biXPelsPerMeter", wintypes.LONG),
                ("biYPelsPerMeter", wintypes.LONG), ("biClrUsed", wintypes.DWORD),
                ("biClrImportant", wintypes.DWORD)]


class _BLEND(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_byte), ("BlendFlags", ctypes.c_byte), ("SourceConstantAlpha", ctypes.c_ubyte),
                ("AlphaFormat", ctypes.c_byte)]


def _prototypes():
    H, I, V = wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p
    user32.RegisterClassW.argtypes, user32.RegisterClassW.restype = [ctypes.POINTER(_WNDCLASS)], wintypes.ATOM
    user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD, I, I, I,
                                       I, H, H, H, V]
    user32.CreateWindowExW.restype = wintypes.HWND
    user32.DestroyWindow.argtypes, user32.IsWindow.argtypes = [wintypes.HWND], [wintypes.HWND]
    user32.ShowWindow.argtypes = [wintypes.HWND, I]
    user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, I, I, I, I, wintypes.UINT]
    user32.GetDC.argtypes, user32.GetDC.restype = [wintypes.HWND], H
    user32.ReleaseDC.argtypes = [wintypes.HWND, H]
    user32.UpdateLayeredWindow.argtypes = [wintypes.HWND, H, ctypes.POINTER(wintypes.POINT),
                                           ctypes.POINTER(wintypes.SIZE), H, ctypes.POINTER(wintypes.POINT),
                                           wintypes.DWORD, ctypes.POINTER(_BLEND), wintypes.DWORD]
    user32.UpdateLayeredWindow.restype = wintypes.BOOL
    gdi32.CreateCompatibleDC.argtypes, gdi32.CreateCompatibleDC.restype = [H], H
    gdi32.CreateDIBSection.argtypes = [H, ctypes.POINTER(_BITMAPINFOHEADER), wintypes.UINT, ctypes.POINTER(V), H,
                                       wintypes.DWORD]
    gdi32.CreateDIBSection.restype = H
    gdi32.SelectObject.argtypes, gdi32.SelectObject.restype = [H, H], H
    gdi32.DeleteObject.argtypes, gdi32.DeleteDC.argtypes = [H], [H]
    kernel32.GetModuleHandleW.argtypes, kernel32.GetModuleHandleW.restype = [wintypes.LPCWSTR], H


_prototypes()
_registered = []


def _set_owner(hwnd, owner):
    put = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
    put.argtypes, put.restype = [wintypes.HWND, ctypes.c_int, ctypes.c_void_p], ctypes.c_void_p
    user32.GetWindow.argtypes, user32.GetWindow.restype = [wintypes.HWND, wintypes.UINT], wintypes.HWND
    put(hwnd, -8, owner)


class Layer:

    def __init__(self, rect):
        hinst = kernel32.GetModuleHandleW(None)
        if not _registered:
            cls = _WNDCLASS()
            cls.lpfnWndProc = ctypes.cast(user32.DefWindowProcW, ctypes.c_void_p).value
            cls.hInstance, cls.lpszClassName = hinst, CLASS_NAME
            user32.RegisterClassW(ctypes.byref(cls))
            _registered.append(cls)
        self.rect = tuple(rect)
        self.hwnd = user32.CreateWindowExW(
            EX_LAYERED | EX_TRANSPARENT | EX_TOPMOST | EX_TOOLWINDOW | EX_NOACTIVATE, CLASS_NAME, "ZClash overlay",
            WS_POPUP, rect[0], rect[1], rect[2] - rect[0], rect[3] - rect[1], None, None, hinst, None)
        if not self.hwnd:
            raise OSError(f"could not create the overlay window (error {ctypes.get_last_error()})")
        self.click_through = True
        user32.ShowWindow(self.hwnd, 4)

    def move(self, rect):
        self.rect = tuple(rect)

    def push(self, img):
        w, h = img.size
        if OPACITY < 0.995:
            img = img.copy()
            img.putalpha(img.getchannel("A").point(lambda v: int(v * OPACITY)))
        data = img.convert("RGBa").tobytes("raw", "BGRa")
        screen = user32.GetDC(None)
        mem = gdi32.CreateCompatibleDC(screen)
        head = _BITMAPINFOHEADER(ctypes.sizeof(_BITMAPINFOHEADER), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        bits = ctypes.c_void_p()
        bmp = gdi32.CreateDIBSection(screen, ctypes.byref(head), 0, ctypes.byref(bits), None, 0)
        try:
            if not bmp or not bits:
                return False
            ctypes.memmove(bits, data, len(data))
            old = gdi32.SelectObject(mem, bmp)
            ok = user32.UpdateLayeredWindow(
                self.hwnd, screen, ctypes.byref(wintypes.POINT(self.rect[0], self.rect[1])),
                ctypes.byref(wintypes.SIZE(w, h)), mem, ctypes.byref(wintypes.POINT(0, 0)), 0,
                ctypes.byref(_BLEND(0, 0, 255, 1)), 2)
            gdi32.SelectObject(mem, old)
            return bool(ok)
        finally:
            if bmp:
                gdi32.DeleteObject(bmp)
            gdi32.DeleteDC(mem)
            user32.ReleaseDC(None, screen)

    def on_top(self, owner=None):
        flags = 0x1 | 0x2 | 0x10
        if not owner:
            if getattr(self, "owner", None) is None:
                user32.SetWindowPos(self.hwnd, wintypes.HWND(-1), 0, 0, 0, 0, flags)
            return
        if getattr(self, "owner", None) == owner:
            return
        self.owner = owner
        _set_owner(self.hwnd, None)
        above = user32.GetWindow(owner, 3)
        while above and above == self.hwnd:
            above = user32.GetWindow(above, 3)
        user32.SetWindowPos(self.hwnd, wintypes.HWND(1), 0, 0, 0, 0, flags)
        user32.SetWindowPos(self.hwnd, wintypes.HWND(above or 0), 0, 0, 0, 0, flags)
        _set_owner(self.hwnd, owner)

    def exists(self):
        return bool(self.hwnd) and bool(user32.IsWindow(self.hwnd))

    def close(self):
        if self.hwnd:
            user32.DestroyWindow(self.hwnd)
            self.hwnd = None


def sample_scene(w, h):
    def tile(cx, cy, r=0.028):
        return [(w * (cx - r), h * (cy - r * 0.5)), (w * (cx + r), h * (cy - r * 0.5)),
                (w * (cx + r * 1.03), h * (cy + r * 0.5)), (w * (cx - r * 1.03), h * (cy + r * 0.5))]

    cards = [(w * x, h * 0.916) for x in (0.196, 0.329, 0.46, 0.591)]
    return {
        "steps": [
            {"k": 0, "card": "Hog Rider", "from": cards[1], "to": (w * 0.30, h * 0.52), "quad": tile(0.30, 0.52), "wait": 0},
            {"k": 1, "card": "Ice Spirit", "from": cards[3], "to": (w * 0.36, h * 0.58), "quad": tile(0.36, 0.58), "wait": 2},
            {"k": 2, "card": "Cannon", "from": cards[0], "to": (w * 0.58, h * 0.63), "quad": tile(0.58, 0.63), "wait": 6},
        ],
        "action": {"from": cards[2], "to": (w * 0.72, h * 0.60), "card": "Musketeer", "dry": False, "age": 0.35},
        "status": {"state": "ACTIVE", "enabled": True, "placements": 7,
                   "detail": "plan 0.4s old, score +312: Hog Rider at the bridge"},
        "note": "sim: Hog Rider left bridge, +312 over waiting",
        "age": "0.5s",
    }


def _backdrop(w, h):
    yy, xx = np.mgrid[0:h, 0:w]
    g = 105 + 30 * np.sin(xx / w * 18 * math.pi) * np.sin(yy / h * 32 * math.pi)
    arr = np.stack([g * 0.55, g, g * 0.42, np.full_like(g, 255)], -1)
    arr[int(h * 0.455):int(h * 0.50)] = (70, 150, 190, 255)
    arr[int(h * 0.84):] = (58, 44, 36, 255)
    return Image.fromarray(arr.clip(0, 255).astype(np.uint8), "RGBA")


if __name__ == "__main__":
    import time
    out = sys.argv[1] if len(sys.argv) > 1 else "overlay_preview.png"
    if len(sys.argv) > 2:
        STYLE = sys.argv[2]
    frames = int(sys.argv[3]) if len(sys.argv) > 3 else 1
    W, H = 569, 1011
    scene = sample_scene(W, H)
    if STYLE != "legacy":
        scene["steps"] = scene["steps"][:1]
    scene["digs"] = [{"at": (W * 0.70, H * 0.30), "quad": [(W * 0.66, H * 0.285), (W * 0.74, H * 0.285), (W * 0.742, H * 0.315), (W * 0.658, H * 0.315)],
                      "label": "Barrel", "exact": True, "foe": True}]
    act = scene.pop("action")
    base = render_base(scene, W, H)
    took = []
    for i in range(frames):
        t0 = time.perf_counter()
        scene["action"] = dict(act, age=0.1 + i * 0.15) if i * 0.15 < 1.0 else None
        pic = render(scene, W, H, base, t=i * 0.15)
        took.append(time.perf_counter() - t0)
        back = _backdrop(W, H)
        back.alpha_composite(pic)
        back.save(out if frames == 1 else out.replace(".png", f"_{i:02d}.png"))
    print(f"{STYLE}: {frames} frame(s), {sum(took) / len(took) * 1000:.0f} ms each (worst {max(took) * 1000:.0f}) -> {out}")
