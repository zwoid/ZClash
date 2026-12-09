import argparse
import ctypes
import json
import os
import sys
import time
import tkinter as tk
from ctypes import wintypes
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths
LAYOUTS = paths.DATA / "overlay_layouts.json"
KEY = "#010203"
TOWERS = [("Red king tower", 9000, 3000), ("Red LEFT princess tower", 3500, 6500),
          ("Red RIGHT princess tower", 14500, 6500), ("Blue LEFT princess tower", 3500, 25500),
          ("Blue RIGHT princess tower", 14500, 25500), ("Blue king tower", 9000, 29000)]
COLOURS = ["#ffe14d", "#ffa94d", "#ff7b6b"]
KEY_NAME = "F8"
FADE_S = 0.45
SHOW_DIG = False


_DIG_AT = {}


def dig_marks(st, mapping, w, h):
    if not SHOW_DIG or not st:
        return []
    from fish_worker import History
    out = []
    for u in st.get("units") or []:
        if u.get("kind") == "projectile" and u.get("aim_x") is not None and "GoblinBarrel" in (u.get("name") or "") + (u.get("unit") or ""):
            x, y, r = u["aim_x"], u["aim_y"], 1000
            quad = [mapping(x + dx, y + dy) for dx, dy in ((-r, -r), (r, -r), (r, r), (-r, r))]
            tx, ty = mapping(x, y)
            out.append({"at": (round(tx * w, 1), round(ty * h, 1)), "quad": [(round(a * w, 1), round(b * h, 1)) for a, b in quad],
                        "label": "Barrel (empty)" if "_Decoy" in (u.get("unit") or "") else "Barrel", "exact": True, "foe": u.get("team") != 1})
            continue
        if u.get("kind") != "unit" or not History.underground(u):
            continue
        un = u.get("unit") or ""
        if not (un == "Miner" or un.endswith("Dig")):
            continue
        exact = u.get("dig_x") is not None
        x, y = History.dig_guess(st, u)
        here, ms = (u["x"], u["y"]), st.get("battle_ms")
        seen = _DIG_AT.get(u["id"])
        if seen is None or seen["ms"] != ms:
            seen = _DIG_AT[u["id"]] = {"ms": ms, "pos": here, "still": seen is not None and seen["pos"] == here}
        if not exact and seen["still"] and abs(u["x"] - 9000) > 800:
            x, y, exact = here[0], here[1], True
        r = 500 if un == "Miner" else 1000
        quad = [mapping(x + dx, y + dy) for dx, dy in ((-r, -r), (r, -r), (r, r), (-r, r))]
        tx, ty = mapping(x, y)
        out.append({"at": (round(tx * w, 1), round(ty * h, 1)), "quad": [(round(a * w, 1), round(b * h, 1)) for a, b in quad],
                    "label": ("Miner" if un == "Miner" else "Drill") + ("" if exact else " ?"), "exact": exact,
                    "foe": u.get("team") != 1})
    return out


def dpi_aware():
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        pass


EMULATOR = {"hwnd": None}


def render_rect():
    user32 = ctypes.windll.user32
    found = []
    tops = {}

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def child(hwnd, _):
        cls = ctypes.create_unicode_buffer(64)
        user32.GetClassNameW(hwnd, cls, 64)
        if cls.value == "RenderWindow" and user32.IsWindowVisible(hwnd):
            r = wintypes.RECT()
            user32.GetWindowRect(hwnd, ctypes.byref(r))
            if r.bottom - r.top > 200:
                found.append((r.left, r.top, r.right, r.bottom))
                tops[found[-1]] = tops.get("now")
        return True

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def top(hwnd, _):
        if user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd):
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, buf, 256)
            if "ldplayer" in buf.value.lower():
                tops["now"] = hwnd
                user32.EnumChildWindows(hwnd, child, 0)
        return True

    user32.EnumWindows(top, 0)
    best = max(found, key=lambda r: (r[2] - r[0]) * (r[3] - r[1])) if found else None
    EMULATOR["hwnd"] = tops.get(best) if best else None
    return best


def load_layouts():
    return json.loads(LAYOUTS.read_text()) if LAYOUTS.exists() else {}


class Mapping:

    def __init__(self, arena_points):
        import numpy as np
        rows = []
        for x, y, fx, fy in arena_points:
            u, v = x / 18000, y / 32000
            rows.append([u, v, 1, 0, 0, 0, -fx * u, -fx * v, -fx])
            rows.append([0, 0, 0, u, v, 1, -fy * u, -fy * v, -fy])
        _, _, vt = np.linalg.svd(np.array(rows, dtype=float))
        self.h = (vt[-1] / vt[-1][-1]).reshape(3, 3)
        self.error = max(((self(x, y)[0] - fx) ** 2 + (self(x, y)[1] - fy) ** 2) ** 0.5 for x, y, fx, fy in arena_points)

    def __call__(self, x, y):
        u, v = x / 18000, y / 32000
        h = self.h
        w = h[2][0] * u + h[2][1] * v + h[2][2]
        return (h[0][0] * u + h[0][1] * v + h[0][2]) / w, (h[1][0] * u + h[1][1] * v + h[1][2]) / w


def make_window(root, rect, click_through, alpha=None):
    win = tk.Toplevel(root)
    win.overrideredirect(True)
    win.attributes("-topmost", True)
    w, h = rect[2] - rect[0], rect[3] - rect[1]
    win.geometry(f"{w}x{h}+{rect[0]}+{rect[1]}")
    cv = tk.Canvas(win, width=w, height=h, highlightthickness=0, bg=KEY if click_through else "black")
    cv.pack()
    if click_through:
        win.attributes("-transparentcolor", KEY)
        win.update_idletasks()
        user32 = ctypes.windll.user32
        hwnd = user32.GetParent(win.winfo_id()) or win.winfo_id()
        GWL_EXSTYLE, LAYERED, TRANSPARENT, NOACTIVATE, TOOLWINDOW = -20, 0x80000, 0x20, 0x08000000, 0x80
        get = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
        put = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
        get.restype = ctypes.c_ssize_t
        get.argtypes = [wintypes.HWND, ctypes.c_int]
        put.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
        put(hwnd, GWL_EXSTYLE, get(hwnd, GWL_EXSTYLE) | LAYERED | TRANSPARENT | NOACTIVATE | TOOLWINDOW)
        win.click_through = bool(get(hwnd, GWL_EXSTYLE) & TRANSPARENT)
    elif alpha is not None:
        win.attributes("-alpha", alpha)
    return win, cv


def follow_rect(win, cv, state):
    rect = render_rect()
    if rect and rect != state.get("rect"):
        state["rect"] = rect
        w, h = rect[2] - rect[0], rect[3] - rect[1]
        win.geometry(f"{w}x{h}+{rect[0]}+{rect[1]}")
        cv.config(width=w, height=h)
    return state.get("rect")


EMOTE_FILE = paths.DATA / "emote_spots.json"
REMATCH_FILE = paths.DATA / "rematch_spot.json"
DEFAULT_ARENA = [[0.5, 0.25], [0.2533, 0.3225], [0.7467, 0.3225], [0.2533, 0.6975], [0.7467, 0.6975], [0.5, 0.7688]]
DEFAULT_CARDS = [[0.1956, 0.916], [0.3289, 0.916], [0.46, 0.916], [0.5911, 0.916]]


def calibrate(name, test=None):
    dpi_aware()
    rect = render_rect()
    if not rect:
        raise SystemExit("emulator window not found (is LDPlayer open and not minimised?)")
    w, h = rect[2] - rect[0], rect[3] - rect[1]
    root = tk.Tk()
    root.withdraw()
    win = tk.Toplevel(root)
    win.overrideredirect(True)
    win.attributes("-topmost", True)
    win.geometry(f"{w}x{h}+{rect[0]}+{rect[1]}")
    cv = tk.Canvas(win, width=w, height=h, highlightthickness=0, bg=KEY)
    cv.pack()
    win.attributes("-transparentcolor", KEY)

    def read(path):
        try:
            return json.loads(Path(path).read_text(encoding="utf-8"))
        except Exception:
            return {}
    lay = load_layouts().get(name) or {}
    emo, rem = read(EMOTE_FILE), read(REMATCH_FILE)
    pts = []

    def add(key, label, colour, spot, need=False):
        ok = bool(spot) and len(spot) == 2
        pts.append({"key": key, "label": label, "colour": colour, "need": need, "on": need or ok,
                    "x": spot[0] * w if ok else 0.0, "y": spot[1] * h if ok else 0.0})

    arena = lay.get("arena") or []
    for i, short in enumerate(("Red king", "Red left", "Red right", "Blue left", "Blue right", "Blue king")):
        add(("tower", i), short, "#00ff66", arena[i][2:4] if len(arena) == 6 else DEFAULT_ARENA[i], need=True)
    cards = lay.get("cards") or []
    for i in range(4):
        add(("card", i), f"Card {i + 1}", "#00e5ff", cards[i] if len(cards) == 4 else DEFAULT_CARDS[i], need=True)
    ab = lay.get("abilities") or []
    for i in range(3):
        add(("ability", i), f"Ability {i + 1}", "#ffe14d", ab[i] if i < len(ab) else None)
    add(("emote", "button"), "Emote button", "#ff7bd5", emo.get("button"))
    add(("emote", "good_luck"), "Good luck", "#ff7bd5", emo.get("good_luck"))
    add(("emote", "good_game"), "Good game", "#ff7bd5", emo.get("good_game"))
    em = emo.get("emotes") or []
    for i in range(8):
        add(("emote", i), f"Emote {i + 1}", "#ff7bd5", em[i] if i < len(em) else None)
    add(("rematch", 0), "Rematch", "#ffa94d", rem.get("spot"))
    BAR = 58
    for n, p in enumerate(q for q in pts if not q["need"]):
        p["park"] = (16.0, BAR + 22.0 + 23 * n)
        if not p["on"]:
            p["x"], p["y"] = p["park"]
    drag = {"p": None}

    def redraw():
        cv.delete("all")
        try:
            m = Mapping([[t[1], t[2], p["x"] / w, p["y"] / h] for t, p in zip(TOWERS, pts[:6])])
            for gx in range(0, 18001, 1000):
                a, b = m(gx, 0), m(gx, 32000)
                cv.create_line(a[0] * w, a[1] * h, b[0] * w, b[1] * h, fill="#0c7a3c")
            for gy in range(0, 32001, 1000):
                a, b = m(0, gy), m(18000, gy)
                cv.create_line(a[0] * w, a[1] * h, b[0] * w, b[1] * h, fill="#0c7a3c" if gy != 16000 else "#35c0ff")
        except Exception:
            pass
        for p in pts:
            x, y, r = p["x"], p["y"], 8
            t = cv.create_text(x + 13, y, text=p["label"], anchor="w", font=("Segoe UI", 8, "bold"),
                               fill=p["colour"] if p["on"] else "#9a9a9a")
            b = cv.bbox(t)
            cv.tag_lower(cv.create_rectangle(b[0] - 2, b[1], b[2] + 2, b[3], fill="#101014", outline=""), t)
            cv.create_oval(x - r, y - r, x + r, y + r, fill=p["colour"] if p["on"] else "#2a2a30",
                           outline="#101014" if p["on"] else "#9a9a9a", width=2)
            cv.create_line(x - 3, y, x + 4, y, fill="#101014")
            cv.create_line(x, y - 3, x, y + 4, fill="#101014")
        cv.create_rectangle(0, 0, w, BAR, fill="#101014", outline="")
        cv.create_text(8, 6, anchor="nw", width=w - 150, fill="white", font=("Segoe UI", 9, "bold"),
                       text=f"Layout '{name}': drag each point onto its place.")
        cv.create_text(8, 24, anchor="nw", width=w - 150, fill="#bbbbbb", font=("Segoe UI", 8),
                       text="Grey points (left) are optional: drag one out to use it, right-click it to put it back. "
                            "The game under this still takes clicks.")
        for tag, text, x0, col in (("save", "Save", w - 136, "#1f8f4e"), ("cancel", "Cancel", w - 68, "#5a2a2a")):
            cv.create_rectangle(x0, 10, x0 + 60, BAR - 12, fill=col, outline="", tags=tag)
            cv.create_text(x0 + 30, BAR / 2 - 1, text=text, fill="white", font=("Segoe UI", 9, "bold"), tags=tag)

    def near(e):
        best = min(pts, key=lambda p: (p["x"] - e.x) ** 2 + (p["y"] - e.y) ** 2)
        return best if (best["x"] - e.x) ** 2 + (best["y"] - e.y) ** 2 <= 16 ** 2 else None

    def press(e):
        drag["p"] = None if e.y < BAR else near(e)

    def move(e):
        p = drag["p"]
        if p is not None:
            p["x"], p["y"], p["on"] = min(max(e.x, 2), w - 2), min(max(e.y, BAR + 2), h - 2), True
            redraw()

    def release(_):
        drag["p"] = None

    def park(e):
        p = None if e.y < BAR else near(e)
        if p is not None and not p["need"]:
            p["on"] = False
            p["x"], p["y"] = p["park"]
            redraw()

    def save(_=None):
        f = lambda p: [round(p["x"] / w, 4), round(p["y"] / h, 4)]
        on = lambda kind: [p for p in pts if p["key"][0] == kind and p["on"]]
        lay_out = dict(lay, arena=[[t[1], t[2]] + f(p) for t, p in zip(TOWERS, pts[:6])], cards=[f(p) for p in pts[6:10]])
        lay_out.pop("abilities", None)
        if on("ability"):
            lay_out["abilities"] = [f(p) for p in on("ability")]
        one = lambda k: next((f(p) for p in on("emote") if p["key"][1] == k), None)
        emo_out = {"button": one("button"), "good_luck": one("good_luck"), "good_game": one("good_game"),
                   "emotes": [f(p) for p in on("emote") if isinstance(p["key"][1], int)]}
        rem_out = {"spot": f(on("rematch")[0]) if on("rematch") else None}
        if rem_out["spot"] and rem.get("patch") and rem.get("spot") and \
                max(abs(a - b) for a, b in zip(rem_out["spot"], rem["spot"])) < 0.002:
            rem_out["patch"] = rem["patch"]
        lf, ef, rf = (LAYOUTS, EMOTE_FILE, REMATCH_FILE) if not test else [Path(test) / n for n in ("layouts.json", "emote.json", "rematch.json")]
        layouts = load_layouts() if not test else {}
        layouts[name] = lay_out
        lf.write_text(json.dumps(layouts, indent=1))
        ef.write_text(json.dumps(emo_out), encoding="utf-8")
        rf.write_text(json.dumps(rem_out), encoding="utf-8")
        err = Mapping(lay_out["arena"]).error * h
        print(f"saved layout '{name}' to {lf}  (worst tower fit error {err:.1f} px; {len(lay_out.get('abilities', []))} ability, "
              f"{len(emo_out['emotes'])} emote spot(s))", flush=True)
        root.destroy()

    cv.bind("<ButtonPress-1>", press)
    cv.bind("<B1-Motion>", move)
    cv.bind("<ButtonRelease-1>", release)
    cv.bind("<Button-3>", park)
    cv.tag_bind("save", "<ButtonPress-1>", save)
    cv.tag_bind("cancel", "<ButtonPress-1>", lambda _: root.destroy())
    win.bind("<Escape>", lambda _: root.destroy())
    win.bind("<Return>", save)
    redraw()
    if test:
        from types import SimpleNamespace as NS
        opt = next(p for p in pts if p["key"] == ("emote", "good_luck"))
        steps = [lambda: press(NS(x=pts[6]["x"] + 3, y=pts[6]["y"])), lambda: move(NS(x=100, y=h - 120)), lambda: release(None),
                 lambda: press(NS(x=opt["x"], y=opt["y"])), lambda: move(NS(x=200, y=300)), lambda: release(None), save]
        for i, fn in enumerate(steps):
            root.after(300 + 150 * i, fn)
    else:
        win.focus_force()
    root.mainloop()


def calibrate_clicks(name, auto=None):
    dpi_aware()
    rect = render_rect()
    if not rect:
        raise SystemExit("emulator window not found (is LDPlayer open and not minimised?)")
    root = tk.Tk()
    root.withdraw()
    win, cv = make_window(root, rect, click_through=False, alpha=0.45)
    w, h = rect[2] - rect[0], rect[3] - rect[1]
    asks = [f"the middle of the BASE of the {t[0]}" for t in TOWERS] + \
           [f"the middle of Blue's hand card {i} (from the left)" for i in (1, 2, 3, 4)]
    clicks = []

    def redraw():
        cv.delete("all")
        for i, (x, y) in enumerate(clicks):
            cv.create_oval(x - 6, y - 6, x + 6, y + 6, outline="#00ff66", width=2)
            cv.create_text(x + 12, y, text=str(i + 1), fill="#00ff66", anchor="w", font=("Segoe UI", 11, "bold"))
        if len(clicks) < len(asks):
            msg = f"Layout '{name}'   {len(clicks) + 1}/{len(asks)}:  click {asks[len(clicks)]}"
        else:
            msg = "Saved. Closing..."
        cv.create_rectangle(0, 0, w, 46, fill="black", outline="")
        cv.create_text(w / 2, 14, text=msg, fill="white", font=("Segoe UI", 10, "bold"), width=w - 10)
        cv.create_text(w / 2, 36, text="left click = mark    right click = undo    Esc = cancel", fill="#bbbbbb",
                       font=("Segoe UI", 8))

    def finish():
        arena = [[t[1], t[2], x / w, y / h] for t, (x, y) in zip(TOWERS, clicks[:6])]
        cards = [[x / w, y / h] for x, y in clicks[6:10]]
        m = Mapping(arena)
        layouts = load_layouts()
        layouts[name] = {"arena": arena, "cards": cards}
        LAYOUTS.write_text(json.dumps(layouts, indent=1))
        for gx in range(0, 18001, 1000):
            a, b = m(gx, 0), m(gx, 32000)
            cv.create_line(a[0] * w, a[1] * h, b[0] * w, b[1] * h, fill="#00ff66")
        for gy in range(0, 32001, 1000):
            a, b = m(0, gy), m(18000, gy)
            cv.create_line(a[0] * w, a[1] * h, b[0] * w, b[1] * h, fill="#00ff66")
        for idx, (cx, cy) in enumerate(cards):
            px, py = cx * w, cy * h
            cv.create_oval(px - 14, py - 14, px + 14, py + 14, outline="#00ffff", width=3)
            cv.create_text(px, py - 22, text=f"C{idx + 1}", fill="#00ffff", font=("Segoe UI", 10, "bold"))
        print(f"saved layout '{name}' to {LAYOUTS}  (worst tower fit error {m.error * h:.1f} px)", flush=True)
        root.after(4000, root.destroy)

    def click(e):
        if len(clicks) < len(asks):
            clicks.append((e.x, e.y))
            redraw()
            if len(clicks) == len(asks):
                finish()

    def undo(_):
        if clicks and len(clicks) < len(asks):
            clicks.pop()
            redraw()

    cv.bind("<Button-1>", click)
    cv.bind("<Button-3>", undo)
    win.bind("<Escape>", lambda _: root.destroy())
    win.focus_force()
    redraw()
    if auto:
        from types import SimpleNamespace
        for i, (x, y) in enumerate(auto):
            root.after(300 + 100 * i, lambda x=x, y=y: click(SimpleNamespace(x=x, y=y)))
    root.mainloop()


def _outlined_text(cv, x, y, text, fill, font, anchor="center"):
    for ox, oy in ((-1, -1), (1, -1), (-1, 1), (1, 1)):
        cv.create_text(x + ox, y + oy, text=text, fill="black", font=font, anchor=anchor)
    cv.create_text(x, y, text=text, fill=fill, font=font, anchor=anchor)


def draw_plan(cv, src, layout, mapping, w, h, placer=None):
    import viewer
    cv.delete("all")
    st = src.state
    ms = st.get("battle_ms") if st else None
    steps, note = viewer.live_plan(src.brain, ms)
    hand = (src.brain.views.get(1) or {}).get("hand") or []
    for k, step in reversed(steps):
        if step["card"] not in hand or hand.index(step["card"]) >= len(layout["cards"]):
            continue
        col = COLOURS[min(k, 2)]
        cx, cy = layout["cards"][hand.index(step["card"])]
        corners = [mapping(step["x"] + dx, step["y"] + dy) for dx, dy in ((-500, -500), (500, -500), (500, 500), (-500, 500))]
        tx, ty = mapping(step["x"], step["y"])
        wid = 4 if k == 0 else 3
        cv.create_line(cx * w, cy * h, tx * w, ty * h, fill="black", width=wid + 3)
        cv.create_line(cx * w, cy * h, tx * w, ty * h, fill=col, width=wid, arrow="last", arrowshape=(16, 20, 7),
                       dash=() if k == 0 else (8, 4))
        cv.create_polygon([c for p in corners for c in (p[0] * w, p[1] * h)], outline=col, fill="", width=wid)
        label = f"{k + 1} {step['card']}"
        if step.get("tick", 0) >= 10:
            label += f" in {step['tick'] / 20:.0f}s"
        top = min(p[1] for p in corners) * h - 10
        _outlined_text(cv, tx * w, top, label, col, ("Segoe UI", 10, "bold"))
    for d in dig_marks(st, mapping, w, h):
        col = "#ff5c5c" if d["foe"] else "#6fb8ff"
        cv.create_polygon([c for q in d["quad"] for c in q], outline=col, fill="", width=3, dash=() if d["exact"] else (5, 4))
        cv.create_oval(d["at"][0] - 5, d["at"][1] - 5, d["at"][0] + 5, d["at"][1] + 5, outline=col, width=2)
        _outlined_text(cv, d["at"][0], min(q[1] for q in d["quad"]) - 10, d["label"], col, ("Segoe UI", 10, "bold"))
    if placer is not None:
        ps = placer.get_status()
        act = ps.get("last_action")
        if act and (time.monotonic() - act["wall_t"]) <= 1.1:
            col = "#00e5ff" if act["dry_run"] else "#39ff6a"
            x1, y1 = act["cfx"] * w, act["cfy"] * h
            x2, y2 = act["tfx"] * w, act["tfy"] * h
            cv.create_line(x1, y1, x2, y2, fill=col, width=3, dash=(6, 4))
            cv.create_oval(x1 - 16, y1 - 16, x1 + 16, y1 + 16, outline=col, width=3)
            cv.create_oval(x2 - 14, y2 - 14, x2 + 14, y2 + 14, outline=col, width=3)
            tag = "DRY" if act["dry_run"] else "PLACED"
            _outlined_text(cv, x2, y2 - 20, f"{tag} {act['card']}", col, ("Segoe UI", 10, "bold"))
        badge_col = {
            "ACTIVE": "#39ff6a", "PLACING": "#39ff6a",
            "DRY-RUN": "#00e5ff", "PAUSED": "#ffa94d",
            "WAITING": "#ffe14d", "ERROR": "#ff5c5c",
        }.get(ps["state"], "#ffffff")
        hint = f"{KEY_NAME} resume" if not ps["enabled"] else f"{KEY_NAME} pause"
        header = f"AUTO: {ps['state']} ({hint})  [{ps['placements']}]"
        _outlined_text(cv, 8, 8, header, badge_col, ("Segoe UI", 9, "bold"), anchor="nw")
        if ps.get("detail"):
            _outlined_text(cv, 8, 24, ps["detail"][:68], "#ffffff", ("Segoe UI", 8), anchor="nw")
    if note:
        _outlined_text(cv, 6, h - 8, note[:70], "#ffe14d", ("Segoe UI", 8), anchor="sw")


def scene_of(src, layout, mapping, w, h, placer=None):
    import re
    import viewer
    st = src.state
    ms = st.get("battle_ms") if st else None
    steps, note = viewer.live_plan(src.brain, ms)
    hand = (src.brain.views.get(1) or {}).get("hand") or []
    scene = {"steps": [], "action": None, "status": None, "note": "", "age": None}
    scene["digs"] = dig_marks(st, mapping, w, h)
    for k, step in steps:
        if step["card"] not in hand or hand.index(step["card"]) >= len(layout["cards"]):
            continue
        cx, cy = layout["cards"][hand.index(step["card"])]
        quad = [mapping(step["x"] + dx, step["y"] + dy) for dx, dy in ((-500, -500), (500, -500), (500, 500), (-500, 500))]
        tx, ty = mapping(step["x"], step["y"])
        tick = step.get("tick", 0)
        scene["steps"].append({"k": k, "card": step["card"], "from": (round(cx * w, 1), round(cy * h, 1)),
                               "to": (round(tx * w, 1), round(ty * h, 1)),
                               "quad": [(round(x * w, 1), round(y * h, 1)) for x, y in quad],
                               "wait": round(tick / 20) if tick >= 10 else 0})
    if placer is not None:
        ps = placer.get_status()
        act = ps.get("last_action")
        if act and (time.monotonic() - act["wall_t"]) <= 1.1:
            scene["action"] = {"from": (act["cfx"] * w, act["cfy"] * h), "to": (act["tfx"] * w, act["tfy"] * h),
                               "card": act["card"], "dry": bool(act["dry_run"]),
                               "age": time.monotonic() - act["wall_t"]}
            for one in scene["steps"]:
                if one["card"] == act["card"]:
                    one["quiet"] = True
        scene["status"] = {"state": ps["state"], "enabled": bool(ps["enabled"]), "placements": ps["placements"],
                           "detail": ps.get("detail") or ""}
    if note:
        aged = re.search(r"\s*\((\d+\.\d)s old\)\s*$", note)
        if aged:
            note = note[:aged.start()]
            scene["age"] = f"{round(float(aged.group(1)) * 2) / 2:.1f}s old"
        scene["note"] = " ".join(note.split())
    return scene


class _Handle:

    def __init__(self, layer, set_layout, close):
        self.layer, self.set_layout, self.close_overlay = layer, set_layout, close
        self.click_through = layer.click_through

    def winfo_exists(self):
        return self.layer.exists()


def attach(root, src, name, placer=None):
    layouts = load_layouts()
    if name not in layouts:
        raise SystemExit(f"no layout '{name}' yet: run  python tools/overlay.py --calibrate {name}"
                         + (f"   (saved: {', '.join(layouts)})" if layouts else ""))
    layout = layouts[name]
    mapping = Mapping(layout["arena"])
    rect = render_rect()
    if not rect:
        raise SystemExit("emulator window not found (is LDPlayer open and not minimised?)")
    try:
        import overlay_draw
        layer = overlay_draw.Layer(rect)
    except Exception as e:
        print(f"[overlay] smooth drawing is not available ({e}); using the plain overlay", file=sys.stderr, flush=True)
        return _attach_classic(root, src, layout, mapping, rect, placer)
    state = {"rect": rect, "layout": layout, "mapping": mapping, "alive": True, "after_id": None,
             "key": None, "base": None, "moving": False, "said": None}

    def set_layout(new_name):
        lays = load_layouts()
        if new_name in lays:
            state["layout"] = lays[new_name]
            state["mapping"] = Mapping(lays[new_name]["arena"])

    def close():
        state["alive"] = False
        if state["after_id"] is not None:
            try:
                root.after_cancel(state["after_id"])
            except Exception:
                pass
            state["after_id"] = None
        layer.close()

    def tick():
        if not state["alive"]:
            return
        if not layer.exists():
            state["alive"] = False
            return
        try:
            r = render_rect()
            if r:
                if r != state["rect"]:
                    state["rect"], state["key"] = r, None
                    layer.move(r)
                w, h = r[2] - r[0], r[3] - r[1]
                scene = scene_of(src, state["layout"], state["mapping"], w, h, placer=placer)
                action = scene.pop("action")
                key = (w, h, repr(scene), overlay_draw.style())
                changed = key != state["key"]
                if changed:
                    state["key"], state["base"] = key, overlay_draw.render_base(scene, w, h)
                live = overlay_draw.moves(scene)
                ghost = None
                if scene["steps"]:
                    state["last_steps"], state["gone_at"] = scene["steps"], None
                elif state.get("last_steps"):
                    if state.get("gone_at") is None:
                        state["gone_at"] = time.monotonic()
                    left = 1.0 - (time.monotonic() - state["gone_at"]) / FADE_S
                    if left > 0:
                        ghost = {"steps": [dict(one, quiet=bool(action and action["card"] == one["card"]) or one.get("quiet", False))
                                           for one in state["last_steps"]], "fade": left}
                    else:
                        state["last_steps"] = None
                if changed or action or state["moving"] or live or ghost:
                    scene["action"], scene["ghost"] = action, ghost
                    state["img"] = overlay_draw.render(scene, w, h, state["base"], t=time.monotonic())
                    layer.push(state["img"])
                state["moving"] = bool(action or ghost)
                state["quick"] = bool(action or live or ghost)
                state["scene"] = scene
            layer.on_top(EMULATOR["hwnd"] if r else None)
        except Exception as e:
            if repr(e) != state["said"]:
                state["said"] = repr(e)
                print(f"[overlay] could not draw: {e!r}", file=sys.stderr, flush=True)
        state["after_id"] = root.after(30 if state.get("quick") else 80, tick)

    win = _Handle(layer, set_layout, close)
    win.scene = lambda: state.get("scene")
    win.image = lambda: state.get("img")
    tick()
    return win, None


def _attach_classic(root, src, layout, mapping, rect, placer=None):
    win, cv = make_window(root, rect, click_through=True)
    state = {"rect": rect, "layout": layout, "mapping": mapping, "alive": True, "after_id": None}

    def set_layout(new_name):
        lays = load_layouts()
        if new_name in lays:
            state["layout"] = lays[new_name]
            state["mapping"] = Mapping(lays[new_name]["arena"])

    def close():
        state["alive"] = False
        if state["after_id"] is not None:
            try:
                root.after_cancel(state["after_id"])
            except Exception:
                pass
            state["after_id"] = None
        try:
            win.destroy()
        except Exception:
            pass

    def tick():
        if not state["alive"]:
            return
        try:
            if not win.winfo_exists():
                state["alive"] = False
                return
            r = follow_rect(win, cv, state)
            if r:
                draw_plan(cv, src, state["layout"], state["mapping"], r[2] - r[0], r[3] - r[1], placer=placer)
            win.attributes("-topmost", True)
        except tk.TclError:
            state["alive"] = False
            return
        state["after_id"] = root.after(80, tick)

    win.set_layout = set_layout
    win.close_overlay = close
    tick()
    return win, cv


def main():
    import auto_placer
    import viewer
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("layout", nargs="?")
    ap.add_argument("--calibrate", metavar="LAYOUT")
    ap.add_argument("--list", action="store_true")
    ap.add_argument("--auto", action="store_true",
                    help="automatically place Blue's planned cards in Training Camp (vs AI)")
    auto_placer.add_auto_args(ap)
    ap.add_argument("--auto-clicks", help="(testing) JSON list of [x, y] window pixels to click during --calibrate")
    ap.add_argument("--replay", help="(testing) play back a saved dump folder instead of reading the game")
    ap.add_argument("--start", type=float, default=0.0)
    ap.add_argument("--snapshot", help="(testing) write the list of drawn items to this file and exit")
    ap.add_argument("--snapshot-after", type=float, default=12.0)
    a = ap.parse_args()
    if a.list:
        for n, lay in load_layouts().items():
            cards = ", ".join(f"({c[0]:.3f},{c[1]:.3f})" for c in lay.get("cards", []))
            print(f"{n} - worst tower fit error {Mapping(lay['arena']).error:.4f} of the picture height  cards=[{cards}]")
        return
    if a.calibrate:
        if a.auto_clicks:
            return calibrate_clicks(a.calibrate, json.loads(a.auto_clicks))
        return calibrate(a.calibrate, os.environ.get("ZCAL_TEST"))
    if not a.layout:
        raise SystemExit(__doc__)
    dpi_aware()
    src = viewer.Source(None, use_sim=True, replay=a.replay, start_s=a.start)
    placer = None
    if a.auto:
        layouts = load_layouts()
        if a.layout not in layouts:
            raise SystemExit(f"no layout '{a.layout}' yet: run  python tools/overlay.py --calibrate {a.layout}"
                             + (f"   (saved: {', '.join(layouts)})" if layouts else ""))
        lay = layouts[a.layout]
        dry_run = a.dry_run or bool(a.replay)
        backend = auto_placer.build_backend(a.input_mode, a.method, a.drag_ms, a.tap_gap_ms, a.screen, dry_run=dry_run)
        placer = auto_placer.AutoPlacer(
            src, lay, Mapping(lay["arena"]), backend,
            dry_run=dry_run, paused=a.paused, min_score=a.min_score,
            max_age_s=a.max_age, cooldown_s=a.cooldown, settle_s=a.settle,
        )
        placer.start()
    root = tk.Tk()
    root.withdraw()
    win, cv = attach(root, src, a.layout, placer=placer)
    mode = " + AUTO-PLACER (F8 pause/resume)" if placer else ""
    print(f"overlay '{a.layout}'{mode} over the emulator; click-through {'on' if getattr(win, 'click_through', False) else 'OFF'}."
          " Ctrl+C here to close.", flush=True)
    if a.snapshot:
        def snap():
            if cv is None:
                Path(a.snapshot).write_text(json.dumps(win.scene(), indent=1), encoding="utf-8")
                return root.destroy()
            lines = [f"{cv.type(i):9} {[round(c) for c in cv.coords(i)]} {cv.itemcget(i, 'fill')} "
                     f"{cv.itemcget(i, 'text') if cv.type(i) == 'text' else ''}" for i in cv.find_all()]
            Path(a.snapshot).write_text(chr(10).join(lines), encoding="utf-8")
            root.destroy()
        root.after(int(a.snapshot_after * 1000), snap)

    def poll():
        root.after(200, poll)
    poll()
    try:
        root.mainloop()
    except KeyboardInterrupt:
        pass
    finally:
        if placer is not None:
            placer.stop()


if __name__ == "__main__":
    main()
