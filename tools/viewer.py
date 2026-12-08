import argparse
import json
import sys
import threading
import time
import tkinter as tk
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

ARENA_W, ARENA_H = 18000, 32000
SCALE = 1 / 40
MARGIN_X, MARGIN_Y = 20, 84
BLUE, RED = "#2f7df6", "#e5343d"
TOWER_R = {"king_tower": 30, "princess_tower": 22}
K = 1.0


ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths
SIM_PY = paths.python_for("sim")


class Brain:

    def __init__(self, use_sim=True, blue_deck=None):
        import cycle
        self.cycle = cycle
        self.blue_deck = list(blue_deck) if blue_deck else []
        self.blue_deck_fixed = bool(blue_deck)
        self.cards = json.loads((ROOT / "gamedata" / "cards.json").read_text())
        self.cost = {}
        for cid, c in self.cards.items():
            if int(cid) // 1000000 in (26, 27, 28):
                self.cost[c["name"]] = c["elixir"]
        self.lock = threading.Lock()
        self.reset()
        self.advice, self.advice_note = None, "model off" if not use_sim else "model starting..."
        if use_sim:
            threading.Thread(target=self.sim_loop, daemon=True).start()
        threading.Thread(target=self.cycle_loop, daemon=True).start()

    def reset(self):
        self.history, self.last_ms = [], None
        self.views = {}
        self.levels = {0: {}, 1: {}}
        self.latest = None

    def feed(self, st):
        ms = st.get("battle_ms")
        if ms is None or len(st.get("players", {})) != 2 or st.get("problems"):
            return
        with self.lock:
            if self.last_ms is not None and ms < self.last_ms - 1000:
                self.reset()
                self.advice = None
            if ms == self.last_ms:
                return
            self.last_ms = ms
            slim = {"battle_ms": ms, "players": st["players"],
                    "units": [{k: u.get(k) for k in ("id", "team", "kind", "card", "name")} for u in st["units"]]}
            self.history.append(slim)
            self.latest = st
            deck = st["players"].get("1", {}).get("deck")
            if deck:
                for x in deck:
                    self.levels[1][x["card"]] = x["level"]
                if not self.blue_deck_fixed:
                    self.blue_deck = [x["card"] for x in deck]
            for u in st["units"]:
                if u["kind"] in ("unit", "projectile", "area_effect") and u.get("name") and u["card"] > 0                         and 1 <= (u.get("level") or 0) <= 16:
                    self.levels[u["team"]].setdefault(self.cycle.base_name(u["name"]), u["level"])

    def _keep_slow(self, name, req, took, ans):
        if not paths.LOGS_ON:
            return
        try:
            paths.LOGS.mkdir(exist_ok=True)
            with open(paths.LOGS / name, "a", encoding="utf-8") as f:
                f.write(json.dumps({"wall": time.strftime("%Y-%m-%d %H:%M:%S"), "took": round(took, 2),
                                    "answer": ans, "request": req}, default=str) + chr(10))
        except Exception:
            pass

    def cycle_loop(self):
        cy = self.cycle
        while True:
            time.sleep(0.4)
            a = getattr(self, "_asked", None)
            if a and not a[2] and time.time() - a[0] > 3.0:
                a[2] = True
                self._keep_slow("stuck_requests.jsonl", a[1], time.time() - a[0], None)
            with self.lock:
                hist = list(self.history)
            if not hist:
                continue
            try:
                plays = cy.extract_plays(self.cards, hist)
            except Exception as e:
                self.views = {t: {"problem": f"tracker error: {e}"} for t in (0, 1)}
                continue
            views = {}
            seen_blue = []
            for p in plays:
                if p["team"] == cy.BLUE and p["card"] != "?" and p["card"] not in seen_blue:
                    seen_blue.append(p["card"])
            if not self.blue_deck_fixed:
                if any(c not in self.blue_deck for c in seen_blue):
                    self.blue_deck = seen_blue
            deck = self.blue_deck if len(self.blue_deck) == 8 and all(c in self.blue_deck for c in seen_blue) else None
            for team in (cy.BLUE, cy.RED):
                tr = cy.Tracker(deck if team == cy.BLUE else None)
                mine = [p for p in plays if p["team"] == team]
                for p in mine:
                    tr.play(p["card"])
                counter = hist[-1]["players"][str(team)]["cards_played"]
                if hist[0]["players"][str(team)]["cards_played"] > 0 or len(mine) != counter:
                    views[team] = {"problem": "joined mid-battle: restart the replay to track the cycle"}
                else:
                    views[team] = tr.view()
            me = hist[-1]["players"].get("1", {})
            if me.get("hand"):
                hand, nxt = list(me["hand"]), me.get("next")
                old_v = views.get(cy.BLUE) or {}
                queue = old_v.get("queue") if "problem" not in old_v and old_v.get("plays", 0) >= 4 else None
                if not queue or queue[0] != nxt or any(c in hand for c in queue):
                    rest = [c for c in self.blue_deck if c not in hand and c != nxt]
                    queue = ([nxt] if nxt else []) + rest[:3]
                fresh = [c for c in hand + ([nxt] if nxt else []) if c not in self.blue_deck]
                if not self.blue_deck_fixed and len(self.blue_deck) + len(fresh) > 8:
                    self.blue_deck = []
                for c in hand + ([nxt] if nxt else []):
                    if c not in self.blue_deck and not self.blue_deck_fixed and len(self.blue_deck) < 8:
                        self.blue_deck.append(c)
                views[cy.BLUE] = {"plays": max(4, old_v.get("plays", 0)), "hand": hand, "hand_unknown": 0,
                                  "queue": queue, "next": nxt, "certain": True, "read": True,
                                  "deck_known": list(self.blue_deck), "deck_unknown": 8 - len(self.blue_deck)}
            self.views = views

    def restart_model(self):
        self._restart = True
        p = getattr(self, "_proc", None)
        if p is not None:
            try:
                p.kill()
            except Exception:
                pass

    def sim_loop(self):
        while True:
            self._restart = False
            self._sim_once()
            if not self._restart:
                return
            self.advice, self.advice_note = None, "model starting..."

    def _sim_once(self):
        import subprocess
        if not SIM_PY.exists():
            self.advice_note = "model not installed (.venv-sim missing)"
            return
        try:
            worker = "fish_worker.py"
            self.worker = worker
            proc = subprocess.Popen([str(SIM_PY), str(ROOT / "tools" / worker)], stdin=subprocess.PIPE,
                                    stdout=subprocess.PIPE, text=True, bufsize=1,
                                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            import atexit
            atexit.register(proc.kill)
            self._proc = proc
            proc.stdout.readline()
        except Exception as e:
            self.advice_note = f"model failed to start: {e}"
            return
        self.advice_note = "model ready"
        asked_ms = None
        while proc.poll() is None:
            time.sleep(0.02)
            with self.lock:
                st, views = self.latest, dict(self.views)
                levels = {str(k): dict(v) for k, v in self.levels.items()}
            blue, red = views.get(1), views.get(0)
            if st is None or not blue or not red:
                continue
            if asked_ms is not None and st["battle_ms"] < asked_ms:
                asked_ms = None
            if st["battle_ms"] == asked_ms:
                continue
            if "problem" in blue or blue.get("plays", 0) < 4 or not blue.get("hand"):
                self.advice = None
                self.advice_note = blue.get("problem") or "waiting for your hand"
                continue
            if "problem" in red:
                red = {"plays": 0, "queue": [], "hand": []}
            asked_ms = st["battle_ms"]
            towers = {str(u["team"]): u["level"] for u in st["units"] if u["kind"] == "king_tower"}
            req = {"state": st, "blue": blue, "red": red, "levels": levels, "tower_level": towers}
            try:
                self._asked = [time.time(), req, False]
                proc.stdin.write(json.dumps(req) + chr(10))
                proc.stdin.flush()
                ans = json.loads(proc.stdout.readline())
                took = time.time() - self._asked[0]
                self._asked = None
                if took > 1.5:
                    self._keep_slow("slow_answers.jsonl", req, took, ans)
            except Exception as e:
                self._keep_slow("slow_answers.jsonl", req, -1.0, {"error": f"model stopped: {e}"})
                self.advice_note = f"model stopped: {e}"
                return
            if ans.get("error"):
                self.advice, self.advice_note = None, "model: " + ans["error"][:70]
            else:
                ans["hand_at"] = list(blue["hand"])
                self.advice = ans
                self.advice_note = ans.get("note") or "plays " + ans["plan"][0]["card"]
        self.advice_note = "model stopped"


class Source:

    def __init__(self, follow, use_sim=True, blue_deck=None, replay=None, speed=1.0, start_s=0.0):
        self.state, self.status, self.stamp = None, "starting...", 0.0
        self.follow, self.replay, self.speed, self.start_s = follow, replay, speed, start_s
        self.brain = Brain(use_sim, blue_deck)
        target = self.run_replay if replay else self.run_follow if follow else self.run_live
        threading.Thread(target=target, daemon=True).start()

    def run_replay(self):
        states = []
        with open(Path(self.replay) / "state.jsonl", encoding="utf-8") as f:
            for line in f:
                r = json.loads(line)
                if r.get("type") == "state" and r.get("battle_ms") is not None:
                    states.append(r)
        t0, ms0 = time.monotonic(), None
        for r in states:
            if r["battle_ms"] < self.start_s * 1000:
                self.brain.feed(r)
                continue
            if ms0 is None:
                ms0, t0 = r["battle_ms"], time.monotonic()
                time.sleep(1.0)
            wait = (r["battle_ms"] - ms0) / 1000 / self.speed - (time.monotonic() - t0)
            if wait > 0:
                time.sleep(wait)
            self.state, self.stamp = r, time.monotonic()
            self.status = "; ".join(r.get("problems", [])[:2]) or "ok"
            self.brain.feed(r)
        self.status = "end of the saved dump"

    def run_live(self):
        import dumper
        cards_file = Path(__file__).resolve().parent.parent / "gamedata" / "cards.json"
        cards = json.loads(cards_file.read_text()) if cards_file.exists() else {}
        while True:
            try:
                conn = dumper.Conn()
                battle = dumper.Battle(conn, cards)
                while True:
                    if battle.mgr is None:
                        self.status = "looking for a battle..."
                        if not battle.locate():
                            self.state = None
                            self.status = "waiting for a battle"
                            time.sleep(2)
                            continue
                    st, info = battle.read()
                    if st is None:
                        battle.mgr = None
                        continue
                    self.state, self.stamp = st, time.monotonic()
                    self.status = "; ".join(info[:2]) if info else "ok"
                    if info:
                        st = dict(st, problems=info)
                        if paths.LOGS_ON and time.time() - getattr(self, "_info_at", 0) > 2:
                            self._info_at = time.time()
                            try:
                                paths.LOGS.mkdir(exist_ok=True)
                                with open(paths.LOGS / "read_problems.jsonl", "a", encoding="utf-8") as f:
                                    f.write(json.dumps({"wall": time.strftime("%Y-%m-%d %H:%M:%S"),
                                                        "ms": st.get("battle_ms"), "problems": info[:6]}) + chr(10))
                            except Exception:
                                pass
                    self.brain.feed(st)
                    time.sleep(0.03)
            except Exception as e:
                self.state, self.status = None, f"cannot read: {e}"
                time.sleep(2)

    def run_follow(self):
        path = Path(self.follow) / "state.jsonl"
        while not path.exists():
            self.status = f"waiting for {path}"
            time.sleep(1)
        with open(path, encoding="utf-8") as f:
            f.seek(0, 2)
            self.status = "waiting for the dumper to write..."
            while True:
                line = f.readline()
                if not line:
                    time.sleep(0.02)
                    continue
                if not line.endswith("\n"):
                    continue
                rec = json.loads(line)
                if rec.get("type") == "state":
                    self.state, self.stamp = rec, time.monotonic()
                    self.status = "; ".join(rec.get("problems", [])[:2]) or "ok"
                    self.brain.feed(rec)
                elif rec.get("type") == "event":
                    self.status = rec.get("event", "")


def xy(u):
    return MARGIN_X + u["x"] * SCALE, MARGIN_Y + u["y"] * SCALE


def draw(cv, src):
    cv.delete("all")
    w, h = ARENA_W * SCALE, ARENA_H * SCALE
    x0, y0 = MARGIN_X, MARGIN_Y
    cv.create_rectangle(x0, y0, x0 + w, y0 + h, fill="#5d9c4a", outline="#333")
    cv.create_rectangle(x0, y0 + h / 2 - 20, x0 + w, y0 + h / 2 + 20, fill="#49b6c9", outline="")
    for bx in (3500, 14500):
        cv.create_rectangle(x0 + (bx - 1000) * SCALE, y0 + h / 2 - 22, x0 + (bx + 1000) * SCALE, y0 + h / 2 + 22,
                            fill="#b98a55", outline="")
    st = src.state
    if st is None:
        cv.create_text(x0 + w / 2, y0 + h / 2, text=src.status, fill="white", font=("Segoe UI", 12, "bold"))
        return
    order = {"area_effect": 0, "king_tower": 1, "princess_tower": 1, "unit": 2, "projectile": 3, "other": 3}
    for u in sorted(st["units"], key=lambda u: order.get(u["kind"], 3)):
        if u["team"] not in (0, 1):
            continue
        col = BLUE if u["team"] == 1 else RED
        x, y = xy(u)
        kind = u["kind"]
        if kind in TOWER_R:
            r = TOWER_R[kind] * K
            dead = u["hp"] is not None and u["hp"] <= 0
            cv.create_oval(x - r, y - r, x + r, y + r, fill="#777" if dead else col, outline="black", width=2)
            cv.create_text(x, y - 7, text="-" if u["hp"] is None else str(u["hp"]), fill="white",
                           font=("Segoe UI", 11, "bold"))
            cv.create_text(x, y + 9, text=f"lvl {u['level']}", fill="white", font=("Segoe UI", 8))
        elif kind == "unit":
            r = max(6, 9 * K)
            cv.create_oval(x - r, y - r, x + r, y + r, fill=col, outline="gold" if u.get("evolved") else "white" if u.get("hero") else "black",
                           width=3 if u.get("evolved") or u.get("hero") else 1)
            if u["hp"] is not None and u["max_hp"]:
                frac = max(0.0, min(1.0, u["hp"] / u["max_hp"]))
                bx0, by0, bw = x - 16, y - r - 9, 32
                cv.create_rectangle(bx0, by0, bx0 + bw, by0 + 5, fill="#222", outline="black")
                cv.create_rectangle(bx0, by0, bx0 + bw * frac, by0 + 5, fill=col, outline="")
            cv.create_text(x - 22, y - r - 7, text=str(u["level"]), fill="white", font=("Segoe UI", 8, "bold"))
            cv.create_text(x, y + r + 7, text=unit_label(u),
                           fill="white", font=("Segoe UI", 7))
        elif kind == "area_effect":
            cv.create_oval(x - 40, y - 40, x + 40, y + 40, outline=col, width=2, dash=(4, 3))
        else:
            cv.create_oval(x - 3, y - 3, x + 3, y + 3, fill=col, outline="")
    ms = st.get("battle_ms")
    n = sum(1 for u in st["units"] if u["kind"] == "unit")
    age = time.monotonic() - src.stamp
    brain = src.brain
    box_h = MARGIN_Y - 34
    strips = {"0": (22, 10), "1": (y0 + h + 6, y0 + h + MARGIN_Y - 12)}
    centres = {}
    for team in ("0", "1"):
        p = st["players"].get(team)
        top, ty = strips[team]
        col = RED if team == "0" else BLUE
        if p:
            cv.create_text(x0, ty, anchor="w", fill=col, font=("Segoe UI", 11, "bold"),
                           text=f"elixir {p['elixir']:.1f}   played {p['cards_played']}")
        view = brain.views.get(int(team))
        centres[team] = draw_hand(cv, view, brain.cost, col, x0, top, w, box_h, p["elixir"] if p else 0)
    cv.create_text(x0 + w, strips["0"][1], anchor="e", fill="white", font=("Segoe UI", 9),
                   text=f"clock {ms / 1000:.1f}s   {n} troops" if ms is not None else "")

    live, note = live_plan(brain, ms)
    colours = ["#ffe14d", "#ffa94d", "#ff7b6b"]
    half = 500 * SCALE
    for k, st in reversed(live):
        if st["card"] not in centres["1"]:
            continue
        col = colours[min(k, 2)]
        tx, ty = MARGIN_X + st["x"] * SCALE, MARGIN_Y + st["y"] * SCALE
        cx, cy = centres["1"][st["card"]]
        cv.create_line(cx, cy, tx, ty, fill=col, width=3 if k == 0 else 2, arrow="last",
                       dash=() if k == 0 else (6, 3))
        cv.create_rectangle(tx - half, ty - half, tx + half, ty + half, outline=col, width=3 if k == 0 else 2)
        label = f"{k + 1} {st['card']}"
        if st.get("tick", 0) >= 10:
            label += f" in {st['tick'] / 20:.0f}s"
        cv.create_text(tx, ty - half - 8 - 11 * (k % 2), text=label, fill=col, font=("Segoe UI", 9, "bold"))
    status = src.status if src.status != "ok" else ""
    if age > 1.5:
        status = f"no new data for {age:.0f}s  {status}"
    cv.create_text(x0 + w, strips["1"][1], anchor="e", fill="#ffd34d", font=("Segoe UI", 8),
                   text=(status or note)[:64])


def live_plan(brain, ms):
    adv, note = brain.advice, brain.advice_note
    hand = (brain.views.get(1) or {}).get("hand") or []
    if not (adv and ms is not None and adv.get("ms") is not None and 0 <= ms - adv["ms"] <= 9000):
        return [], note
    steps = adv.get("plan") or ([adv["best"]] if adv.get("best") else [])
    live = [(k, st) for k, st in enumerate(steps) if st["card"] in hand or st.get("ability")]
    if not steps and adv.get("hand_at") == hand:
        note = "waiting   " + note
    if live or not steps:
        note += f"   ({max(0, (ms - adv['ms']) / 1000):.1f}s old)"
    return live, note


def unit_label(u):
    own = u.get("unit")
    if own:
        return own[:18]
    return (u["name"] or str(u["card"])) + (" EVO" if u.get("evolved") else "") + (" HERO" if u.get("hero") else "")


def draw_hand(cv, view, cost, col, x0, top, w, box_h, elixir):
    centres = {}
    if not view:
        return centres
    if "problem" in view:
        cv.create_text(x0, top + box_h / 2, anchor="w", fill="#bbb", font=("Segoe UI", 8), text=view["problem"][:70])
        return centres
    if view["plays"] < 4:
        known = ", ".join(view.get("hand_candidates") or []) or "nothing shown yet"
        cv.create_text(x0, top + box_h / 2, anchor="w", fill="#bbb", font=("Segoe UI", 8), width=w,
                       text=f"hand unknown until the 4th play ({view['plays']} so far). Seen: {known}")
        return centres
    slots = list(view["hand"]) + ["?"] * view["hand_unknown"]
    bw = w / 5.3
    for i, name in enumerate(slots[:4]):
        bx = x0 + i * (bw + 3)
        c = cost.get(name, "")
        affordable = name != "?" and str(c).isdigit() and int(c) <= elixir
        cv.create_rectangle(bx, top, bx + bw, top + box_h, fill="#2b3340" if name != "?" else "#1c2026",
                            outline=col if affordable else "#555", width=2)
        cv.create_text(bx + bw / 2, top + box_h / 2 - 5, text=name[:11], fill="white" if affordable else "#999",
                       font=("Segoe UI", 7, "bold"))
        cv.create_text(bx + bw / 2, top + box_h / 2 + 8, text=str(c), fill="#e17bf5", font=("Segoe UI", 8, "bold"))
        if name != "?":
            centres[name] = (bx + bw / 2, top + box_h / 2)
    nx = x0 + 4 * (bw + 3) + 4
    cv.create_rectangle(nx, top + 6, x0 + w, top + box_h, outline="#777", dash=(3, 2))
    cv.create_text((nx + x0 + w) / 2, top + box_h / 2 - 3, text="next", fill="#999", font=("Segoe UI", 6))
    cv.create_text((nx + x0 + w) / 2, top + box_h / 2 + 8, text=(view.get("next") or "?")[:9], fill="white",
                   font=("Segoe UI", 7))
    return centres


def emulator_rect():
    import ctypes
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    found = []

    @ctypes.WINFUNCTYPE(ctypes.c_bool, wintypes.HWND, wintypes.LPARAM)
    def each(hwnd, _):
        if user32.IsWindowVisible(hwnd) and not user32.IsIconic(hwnd):
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, buf, 256)
            if "ldplayer" in buf.value.lower():
                r = wintypes.RECT()
                user32.GetWindowRect(hwnd, ctypes.byref(r))
                if r.bottom - r.top > 300:
                    found.append((r.left, r.top, r.right, r.bottom))
        return True

    user32.EnumWindows(each, 0)
    return max(found, key=lambda r: (r[2] - r[0]) * (r[3] - r[1])) if found else None


def dock(root):
    try:
        rect = emulator_rect()
    except Exception:
        rect = None
    if not rect:
        return "emulator window not found; viewer left where Windows put it"
    root.update_idletasks()
    w, sw = root.winfo_width() + 16, root.winfo_screenwidth()
    left, top, right, _ = rect
    if right + w <= sw:
        x, side = right, "right"
    elif left - w >= 0:
        x, side = left - w, "left"
    else:
        x, side = max(0, sw - w), "over the emulator's edge (no free room beside it)"
    root.geometry(f"+{x}+{max(0, top)}")
    return f"emulator at {rect}; viewer placed {side}"


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--no-dock", action="store_true", help="do not move the window next to the emulator")
    ap.add_argument("--no-sim", action="store_true", help="card cycles only, no simulator suggestion")
    ap.add_argument("--blue-deck", help="Blue's 8 cards, comma separated (names as in gamedata/cards.json); "
                    "otherwise learnt by watching the match once and restarting it")
    ap.add_argument("--replay", help="play back a saved dump folder instead of reading the game")
    ap.add_argument("--speed", type=float, default=1.0, help="--replay: playback speed")
    ap.add_argument("--start", type=float, default=0.0, help="--replay: battle second to start showing from")
    ap.add_argument("--follow", help="dumper output folder to follow instead of reading the game directly")
    ap.add_argument("--snapshot-after", type=float, default=15.0)
    ap.add_argument("--snapshot", help="(testing) after a few seconds write the list of drawn items to this file and exit")
    a = ap.parse_args()
    src = Source(a.follow, use_sim=not a.no_sim,
                 blue_deck=[c.strip() for c in a.blue_deck.split(',')] if a.blue_deck else None,
                 replay=a.replay, speed=a.speed, start_s=a.start)
    root = tk.Tk()
    global SCALE, K
    try:
        rect = emulator_rect()
    except Exception:
        rect = None
    avail = min(rect[3] - rect[1] if rect else 10**6, root.winfo_screenheight() - 40) - 40
    field_h = max(400, min(800, avail - 2 * MARGIN_Y))
    SCALE, K = field_h / ARENA_H, field_h / 800
    root.title("CR memory view" + (f" - following {a.follow}" if a.follow else " - live"))
    root.resizable(False, False)
    cv = tk.Canvas(root, width=ARENA_W * SCALE + 2 * MARGIN_X, height=ARENA_H * SCALE + 2 * MARGIN_Y,
                   bg="#20242b", highlightthickness=0)
    cv.pack()
    root.attributes("-topmost", True)
    if not a.no_dock:
        print(dock(root), flush=True)

    def tick():
        draw(cv, src)
        root.after(50, tick)

    if a.snapshot:
        def snap():
            lines = []
            for item in cv.find_all():
                text = cv.itemcget(item, "text") if cv.type(item) == "text" else ""
                fill = cv.itemcget(item, "fill")
                lines.append(f"{cv.type(item):9} {[round(c) for c in cv.coords(item)]} {fill} {text}")
            Path(a.snapshot).write_text(chr(10).join(lines), encoding="utf-8")
            root.destroy()
        root.after(int(a.snapshot_after * 1000), snap)
    tick()
    root.mainloop()


if __name__ == "__main__":
    main()
