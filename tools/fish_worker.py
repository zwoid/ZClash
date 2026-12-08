import json
import math
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths
CONFIG = paths.DATA / "brain.json"
PY = paths.python_for("model")
SERVER = ROOT / "royale" / "rf" / "fish_server.py"
DEFAULT_MODEL = paths.model_file("B-general-12m-424k.pt")
DECIDE_MS = 500
HOLD_MS = 1200
LAND = 20
AHEAD_MS = 500
REPRESS_MS = 5000
LANDING_MS = 1700
SCORE = 999


def config():
    try:
        return json.loads(CONFIG.read_text(encoding="utf-8"))
    except Exception:
        return {}


class History:

    def __init__(self):
        self.rows, self.seen, self.counter, self.fresh = [], set(), {}, []
        self.digs = {}

    @staticmethod
    def underground(u):
        un = u.get("unit") or ""
        return un.endswith("Dig") or (un == "Miner" and u.get("age_ms", 1) == 0)

    @staticmethod
    def dig_guess(st, u):
        if u.get("dig_x") is not None:
            return u["dig_x"], u["dig_y"]
        foe = [t for t in st["units"] if t["team"] != u["team"] and "tower" in t["kind"] and (t.get("hp") or 0) > 0]
        princess = [t for t in foe if t["kind"] == "princess_tower"]
        king = next((t for t in foe if t["kind"] == "king_tower"), None)
        if abs(u["x"] - 9000) > 800:
            side = [t for t in princess if (t["x"] < 9000) == (u["x"] < 9000)]
            t = side[0] if side else king
        else:
            t = min(princess, key=lambda t: t.get("hp") or 0) if princess else king
        return (t["x"], t["y"]) if t else (u["x"], u["y"])

    def follow_digs(self, st, new):
        ms, units = st["battle_ms"], {u["id"]: u for u in st["units"]}
        for uid, d in list(self.digs.items()):
            u, row = units.get(uid), d["row"]
            if u is not None and self.underground(u):
                here = (u["x"], u["y"])
                x, y = here if here == d.get("pos") and abs(u["x"] - 9000) > 800 and u.get("dig_x") is None                     else self.dig_guess(st, u)
                d["seen"], d["pos"] = ms, here
            else:
                if u is None:
                    u = next((n for n in new if n["team"] == d["team"] and n["id"] not in d["not"]
                              and (n.get("unit") or "").startswith("GoblinDrill") and not self.underground(n)), None)
                    if u is None:
                        if ms - d["seen"] > 1500:
                            del self.digs[uid]
                        continue
                    self.fresh = [f for f in self.fresh if f[1]["id"] != u["id"]]
                x, y = d.get("pos") if d.get("pos") and u.get("unit") == "Miner" else (u["x"], u["y"])
                del self.digs[uid]
            row[4], row[5] = x, 32000 - y

    def feed(self, st, base_name, known):
        ms = st["battle_ms"]
        new = []
        for u in st["units"]:
            if u["id"] not in self.seen:
                self.seen.add(u["id"])
                new.append(u)
                if u.get("card", 0) > 0 and u.get("name"):
                    self.fresh.append((ms, u))
        self.follow_digs(st, new)
        self.fresh = [f for f in self.fresh if ms - f[0] <= 1500]
        for team, p in st["players"].items():
            team = int(team)
            n = p["cards_played"] - self.counter.get(team, p["cards_played"])
            self.counter[team] = p["cards_played"]
            if n <= 0:
                continue
            mine = [f for f in self.fresh if f[1]["team"] == team]
            mine.sort(key=lambda f: (f[1]["kind"] != "unit", -f[0]))
            taken = []
            for f in mine:
                name = base_name(f[1]["name"])
                if name in known and name not in [t[0] for t in taken] and \
                        (f[1]["kind"] == "unit" or f[1]["card"] // 1000000 == 28):
                    taken.append((name, f))
                if len(taken) == n:
                    break
            for name, f in taken:
                u = f[1]
                form = 1 if u.get("evolved") else 2 if u.get("hero") else 0
                x, y = u["x"], u["y"]
                if u.get("kind") == "projectile" and u.get("aim_x") is not None:
                    x, y = u["aim_x"], u["aim_y"]
                now = next((v for v in st["units"] if v["id"] == u["id"]), u)
                if self.underground(now):
                    x, y = self.dig_guess(st, now)
                self.rows.append([f[0] // 50 - LAND, 1 - team, name, form, x, 32000 - y])
                if self.underground(now):
                    self.digs[u["id"]] = {"row": self.rows[-1], "team": u["team"], "seen": ms,
                                          "not": {v["id"] for v in st["units"]}}
                self.fresh = [g for g in self.fresh if not (g[1]["team"] == team and base_name(g[1]["name"]) == name)]
        self.rows = self.rows[-160:]


def main():
    cfg = config()
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import cycle
    import position
    import sim_bridge
    model = str(cfg.get("fish") or DEFAULT_MODEL)
    server = subprocess.Popen([str(PY), str(SERVER), model], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True, bufsize=1,
                              env=dict(os.environ, RF_OLD_TABLE="1" if sim_bridge.TABLE == "default" else "0"),
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if not json.loads(server.stdout.readline() or "{}").get("ready"):
        raise SystemExit("the RoyaleFish server did not start")
    print(json.dumps({"ready": True}), flush=True)
    last_ms, held, history, sent, sim, pressed, used, parked = None, None, History(), None, None, {}, set(), None
    decide_ms = max(100, int(cfg.get("fish_decide_ms", DECIDE_MS)))
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        t0 = time.time()
        try:
            req = json.loads(line)
            ms = req["state"]["battle_ms"]
            if last_ms is not None and ms < last_ms - 1000:
                last_ms, held, history, sent, pressed, used, parked = None, None, History(), None, {}, set(), None
            played = int((req["state"]["players"].get(str(cycle.BLUE)) or {}).get("cards_played") or 0)
            if sent and (played != sent["played"] or ms > sent["until"] or ms < sent["ms"]
                         or sent["card"] not in (req["blue"].get("hand") or [])):
                sent = None
            pos = position._from_parts(req)
            b = sim = pos.build(battle=sim)
            t1 = time.time()
            names = list(pos.cat)
            history.feed(req["state"], cycle.base_name, set(names))
            if held and ms <= held["until"] and (held.get("ability") or held["card"] in (req["blue"].get("hand") or [])):
                ans = held["answer"]
            elif not sent and (fin := finishing_rocket(pos, b, req, ms)):
                slot, fx, fy, why = fin[:4]
                step = {"card": fin[4], "x": fx, "y": fy, "tick": 0, "finisher": why}
                ans = {"ms": ms, "took": round(time.time() - t0, 2), "best": dict(step, score=SCORE),
                       "plan": [step], "score": SCORE, "per_card": [dict(step, score=SCORE)], "moves": 1,
                       "hand": fin[5], "lead": 0.0, "late": 0.0, "red_replies": [], "error": None,
                       "clone": {"brain": "fish", "history": len(history.rows), "rule": why}}
                held = {"until": ms + HOLD_MS, "card": step["card"], "answer": ans}
                sent = {"ms": ms, "until": ms + LANDING_MS, "card": step["card"], "played": played}
                last_ms, parked = ms, None
            elif SIEGE_ON and not sent and (sg := siege_answer(pos, b, req, ms)):
                slot, fx, fy, why = sg[:4]
                step = {"card": sg[4], "x": fx, "y": fy, "tick": 0, "siege": why}
                ans = {"ms": ms, "took": round(time.time() - t0, 2), "best": dict(step, score=SCORE),
                       "plan": [step], "score": SCORE, "per_card": [dict(step, score=SCORE)], "moves": 1,
                       "hand": sg[5], "lead": 0.0, "late": 0.0, "red_replies": [], "error": None,
                       "clone": {"brain": "fish", "history": len(history.rows), "rule": why}}
                held = {"until": ms + HOLD_MS, "card": step["card"], "answer": ans}
                sent = {"ms": ms, "until": ms + LANDING_MS, "card": step["card"], "played": played}
                last_ms, parked = ms, None
            elif parked:
                if parked["card"] not in (req["blue"].get("hand") or []) or ms > parked["until"] + 1500:
                    parked = None
                    ans = _wait(ms, t0, "waits")
                elif ms < parked["until"]:
                    ans = _wait(ms, t0, f"holding {parked['card']} {parked.get('why', 'for the goblin barrel')}")
                else:
                    ans = dict(parked["answer"], ms=ms)
                    held = {"until": ms + HOLD_MS, "card": parked["card"], "answer": ans}
                    sent = {"ms": ms, "until": ms + LANDING_MS, "card": parked["card"], "played": played}
                    last_ms, parked = ms, None
            elif sent:
                ans = _wait(ms, t0, f"waiting for {sent['card']} to land")
            elif last_ms is not None and ms - last_ms < decide_ms:
                ans = _wait(ms, t0, "between decisions")
            else:
                last_ms, held = ms, None
                cfg_now = config()
                ahead = max(0, int(cfg_now.get("fish_ahead_ms", AHEAD_MS))) // 50
                ahead_spell = max(0, int(cfg_now.get("fish_ahead_spell_ms", cfg_now.get("fish_ahead_ms", AHEAD_MS)))) // 50
                labels = list(getattr(pos, "blue_labels", []))
                forms = (pos.forms or {}).get(cycle.BLUE, {}) or {}

                def hero_of(state, me, k):
                    uids = me.get("ability_uids") or []
                    who = next((e for e in state.get("entities", []) if k < len(uids) and e[position.I_UID] == uids[k]), None)
                    heroes = [u for u in req["state"]["units"] if u.get("hero") and u.get("team") == cycle.BLUE and u.get("kind") == "unit"]
                    if who is None and heroes:
                        rows = me.get("abilities") or []
                        try:
                            name = names[rows[k][3]]
                        except Exception:
                            name = None
                        same = [u for u in heroes if cycle.base_name(u["name"]) == name]
                        same = same or (heroes if len(heroes) == 1 else [])
                        return min(u["id"] for u in same) if same else None
                    if who is None or not heroes:
                        return None
                    try:
                        x, y = sim_bridge.from_sim(who[position.I_X], who[position.I_Y])
                    except Exception:
                        return None
                    return min(heroes, key=lambda u: (u["x"] - x) ** 2 + (u["y"] - y) ** 2)["id"]

                def ask(b, n):
                    elixir = json.loads(b.state_json())["players"][position.BLUE_SIM]["elixir_milli"]
                    if getattr(pos, "advanced", 0):
                        try:
                            elixir = int(float(req["state"]["players"][str(cycle.BLUE)]["elixir"]) * 1000)
                        except Exception:
                            pass
                    n = max(0, n - int(getattr(pos, "advanced", 0) or 0))
                    if n:
                        b.step([], n)
                    state = json.loads(b.state_json())
                    me = state["players"][position.BLUE_SIM]
                    me["elixir_milli"] = elixir
                    for k, r in enumerate(me.get("abilities") or []):
                        if r and (ms - pressed.get(k, -10 ** 9) < REPRESS_MS or hero_of(state, me, k) in used):
                            r[0] = False
                    hand =[names[c] for c in me["hand"]]
                    shown = labels + hand[len(labels):]
                    deck = list(dict.fromkeys(hand + list(req["blue"].get("deck_known") or [])))
                    allowed = {}
                    if ROCKET_GATE_ON and "Rocket" in hand[:4]:
                        allowed[hand.index("Rocket")] = rocket_cells(state, b)
                    server.stdin.write(json.dumps({"state": state, "names": names, "team": position.BLUE_SIM,
                                                   "deck": deck, "forms": [int(forms.get(c, 0)) for c in deck],
                                                   "history": history.rows, "allowed": allowed}) + chr(10))
                    server.stdin.flush()
                    got = json.loads(server.stdout.readline() or "{}")
                    if got.get("error"):
                        raise RuntimeError("RoyaleFish: " + got["error"])
                    return state, me, hand, shown, got

                t2 = time.time()
                state, me, hand, shown, got = ask(b, ahead)
                mv = got.get("move")
                if mv and mv[0] < 4 and ahead_spell != ahead:
                    try:
                        is_spell = pos.cat_rows[names.index(hand[mv[0]])][position.C_KIND] == "SPELL"
                    except Exception:
                        is_spell = False
                    if is_spell:
                        b = sim = pos.build(battle=sim)
                        state, me, hand, shown, got = ask(b, ahead_spell)
                t3 = time.time()
                move = got.get("move")
                if os.environ.get("FISH_TEST_PRESS") and any(r[0] for r in me.get("abilities") or []):
                    move = [4, 0, 0]
                if not move:
                    ans = _wait(ms, t0, "waits" if got.get("asked") else "nothing affordable")
                elif move[0] >= 4:
                    k = move[0] - 4
                    rows = me.get("abilities") or []
                    row = rows[k] if k < len(rows) else None
                    if not row or not row[0] or ms - pressed.get(k, -10 ** 9) < REPRESS_MS:
                        ans = _wait(ms, t0, "waits (ability pressed a moment ago)")
                    else:
                        pressed[k] = ms
                        gid = hero_of(state, me, k)
                        if gid is not None:
                            used.add(gid)
                        who = next((e for e in state.get("entities", [])
                                    if k < len(me.get("ability_uids") or []) and e[position.I_UID] == me["ability_uids"][k]), None)
                        step = {"card": f"ability {k + 1}", "ability": True, "button": k, "cost": row[2],
                                "x": 9000.0, "y": 25500.0, "tick": 0}
                        if who is not None:
                            try:
                                step["x"], step["y"] = sim_bridge.from_sim(who[position.I_X], who[position.I_Y])
                            except Exception:
                                pass
                        ans = {"ms": ms, "took": round(time.time() - t0, 2), "best": dict(step, score=SCORE),
                               "plan": [step], "score": SCORE, "per_card": [dict(step, score=SCORE)], "moves": 1,
                               "hand": shown, "lead": 0.0, "late": 0.0, "red_replies": [], "error": None,
                               "clone": {"brain": "fish", "history": len(history.rows)}}
                        held = {"until": ms + HOLD_MS, "card": step["card"], "ability": True, "answer": ans}
                else:
                    slot, cx, cy = move
                    off = 500
                    try:
                        foot = position._catalogue()[0][hand[slot]][position.C.index("footprint_tiles")]
                        if foot and foot % 2 == 0:
                            off = 0
                    except Exception:
                        pass
                    dx, dy = sim_bridge.from_sim((cx * 1000 + off) * sim_bridge.MT, (cy * 1000 + off) * sim_bridge.MT)
                    dx, dy, flipped = standing_tower_side(hand[slot], dx, dy, req["state"])
                    step = {"card": shown[slot], "x": dx, "y": dy, "tick": 0}
                    if flipped:
                        step["flipped"] = True
                    ans = {"ms": ms, "took": round(time.time() - t0, 2), "best": dict(step, score=SCORE),
                           "plan": [step], "score": SCORE, "per_card": [dict(step, score=SCORE)], "moves": 1,
                           "hand": shown, "lead": 0.0, "late": 0.0, "red_replies": [], "error": None,
                           "clone": {"brain": "fish", "history": len(history.rows),
                                     "ms_build": round((t1 - t0) * 1000), "ms_describe": round((t2 - t1) * 1000),
                                     "ms_model": round((t3 - t2) * 1000)}}
                    hold_ms, why = 0, "for the goblin barrel"
                    try:
                        kinds = {n: pos.cat_rows[i][position.C_KIND] for i, n in enumerate(names)}
                        if kinds.get(hand[slot]) == "BUILDING":
                            hold_ms, why = old_building_wait_ms(req["state"], dx, dy, kinds), "until the old building is gone"
                        elif pos.cat_rows[names.index(hand[slot])][position.C_KIND] == "SPELL":
                            rolls = b.spell_in_flight_kind(names.index(hand[slot]), 0) == "rolls"
                            hold_ms = -1 if only_decoy(req["state"], dx, dy) else barrel_wait_ms(req["state"], dx, dy, rolls)
                    except Exception:
                        hold_ms = 0
                    if hold_ms == -1:
                        ans = _wait(ms, t0, f"not spending {step['card']} on the decoy barrel")
                    elif hold_ms > 100:
                        parked = {"until": ms + hold_ms, "card": step["card"], "answer": ans, "why": why}
                        ans = _wait(ms, t0, f"holding {step['card']} {why}")
                    else:
                        held = {"until": ms + HOLD_MS, "card": step["card"], "answer": ans}
                        sent = {"ms": ms, "until": ms + LANDING_MS, "card": step["card"], "played": played}
        except BaseException as e:
            if isinstance(e, KeyboardInterrupt):
                break
            ans = {"ms": None, "took": round(time.time() - t0, 2), "best": None, "plan": [], "per_card": [],
                   "moves": 0, "error": str(e) or type(e).__name__}
        try:
            print(json.dumps(ans), flush=True)
        except OSError:
            break
    server.kill()


REGULAR_MS, END_MS = 180000, 300000
LAST_FROM_MS, CLICK_MS = 7000, 600
_ROCKET = {}


def rocket_on_tower(pos):
    import position
    args, kw = pos.reset_call
    key = json.dumps([args[1], kw.get("levels")])
    if key not in _ROCKET:
        _ROCKET[key] = None
        try:
            b = position._new_battle()
            b.reset(0, args[1], 0, 200, [10000, 10000], None, [], levels=kw["levels"],
                    tower_levels=kw.get("tower_levels"), king_levels=kw.get("king_levels"))
            names, types = list(pos.cat), json.loads(b.unit_types_json())
            st = json.loads(b.state_json())
            hand = [names[c] for c in st["players"][position.BLUE_SIM]["hand"]][:4]
            tw = next(e for e in st["entities"] if e[position.I_TEAM] == position.RED_SIM and types[e[position.I_TYPE]] == "PrincessTower")
            res = b.step([(position.BLUE_SIM, hand.index("Rocket"), tw[position.I_X], tw[position.I_Y])], 1)
            if res and res[0][1] == 0:
                for n in range(1, 200):
                    now = next((e for e in json.loads(b.state_json())["entities"] if e[position.I_UID] == tw[position.I_UID]), None)
                    if now is None or now[position.I_HP] < tw[position.I_HP]:
                        _ROCKET[key] = (tw[position.I_HP] - (now[position.I_HP] if now else 0), n)
                        break
                    b.step([], 1)
        except Exception:
            pass
    return _ROCKET[key]


def finishing_rocket(pos, b, req, ms):
    try:
        import cycle
        import position
        if ms is None or ms < REGULAR_MS - LAST_FROM_MS or ms > END_MS:
            return None
        regular = ms < REGULAR_MS
        me = json.loads(b.state_json())["players"][position.BLUE_SIM]
        names = list(pos.cat)
        hand = [names[c] for c in me["hand"]][:4]
        if "Rocket" not in hand:
            return None
        slot = hand.index("Rocket")
        real = (req["state"]["players"].get(str(cycle.BLUE)) or {})
        if float(real.get("elixir") or 0) < float(me["hand_costs"][slot]):
            return None
        if "Rocket" not in [cycle.base_name(c) for c in (req["blue"].get("hand") or [])]:
            return None
        got = rocket_on_tower(pos)
        if not got:
            return None
        dmg, ticks = got
        if ms + ticks * 50 + CLICK_MS > (REGULAR_MS if regular else END_MS):
            return None
        towers = [u for u in req["state"].get("units") or [] if u.get("kind") in ("princess_tower", "king_tower") and (u.get("hp") or 0) > 0]
        foes = sorted((u for u in towers if u["team"] == cycle.RED), key=lambda u: u["hp"])
        ours = sorted((u for u in towers if u["team"] == cycle.BLUE), key=lambda u: u["hp"])
        if not foes or not ours:
            return None
        labels = list(getattr(pos, "blue_labels", []))
        shown = labels + hand[len(labels):]
        t = foes[0]
        if regular:
            if len(ours) < len(foes) and t["hp"] <= dmg:
                return (slot, float(t["x"]), float(t["y"]),
                        f"a tower down with seconds left: Rocket destroys theirs ({t['hp']} left, Rocket does {dmg})", shown[slot], shown)
            return None
        if t["hp"] <= dmg:
            return slot, float(t["x"]), float(t["y"]), f"Rocket destroys the tower ({t['hp']} left, Rocket does {dmg})", shown[slot], shown
        if ms >= END_MS - LAST_FROM_MS and t["hp"] > ours[0]["hp"]:
            return (slot, float(t["x"]), float(t["y"]),
                    f"last seconds: their weakest tower has {t['hp']}, ours {ours[0]['hp']} (Rocket does {dmg})", shown[slot], shown)
    except Exception:
        pass
    return None


ROCKET_GATE_ON = True
ROCKET_MIN_ELIXIR = 15
ROCKET_REACH = 2.0
_TYPES = {}


def rocket_cells(state, b):
    import position
    if "t" not in _TYPES:
        _TYPES["t"] = json.loads(b.unit_types_json())
    types, value = _TYPES["t"], position.sim_tables()["value"]
    T, R = position.T, position.E.index("radius")
    F = position.E.index("footprint")
    towers, troops = [], []
    for e in state.get("entities") or []:
        if e[position.I_TEAM] != position.RED_SIM or (e[position.I_HP] or 0) <= 0:
            continue
        name = types[e[position.I_TYPE]] if 0 <= e[position.I_TYPE] < len(types) else ""
        if name in ("PrincessTower", "KingTower"):
            towers.append([v / T for v in e[F]])
        elif e[position.I_KIND] in (0, 1) and e[position.I_MOUNT] < 0:
            troops.append((e[position.I_X] / T, e[position.I_Y] / T, (e[R] or 0) / T, value.get(e[position.I_TYPE], 0.0)))
    cells = []
    for cy in range(32):
        for cx in range(18):
            x, y = cx + 0.5, cy + 0.5
            if any(math.hypot(x - min(max(x, x0), x1), y - min(max(y, y0), y1)) <= ROCKET_REACH for x0, y0, x1, y1 in towers):
                cells.append(cy * 18 + cx)
                continue
            if sum(v for ux, uy, ur, v in troops if math.hypot(x - ux, y - uy) <= ROCKET_REACH + ur) >= ROCKET_MIN_ELIXIR:
                cells.append(cy * 18 + cx)
    return cells


SIEGE_ON = True
SIEGE_RANGE, SIEGE_NEAR = 13.5, 4.5
SIEGE_TANK_HP, SIEGE_MAX_COST = 1000, 5
_SIEGE_DONE = {}


def siege_answer(pos, b, req, ms):
    try:
        import cycle
        import position
        if ms is None:
            return None
        for k in [k for k, t in _SIEGE_DONE.items() if t > ms or ms - t > 60000]:
            del _SIEGE_DONE[k]
        units = req["state"].get("units") or []
        ours = [u for u in units if u.get("team") == cycle.BLUE]
        towers = [u for u in ours if u.get("kind") in ("princess_tower", "king_tower") and (u.get("hp") or 0) > 0]
        troops = [u for u in ours if u.get("kind") == "unit"]

        def tiles(a, c):
            return math.hypot(a["x"] - c["x"], a["y"] - c["y"]) / 1000.0

        todo = []
        for u in units:
            name = (u.get("unit") or u.get("name") or "").lower()
            if u.get("team") != cycle.RED or u.get("kind") != "unit" or not (name.startswith("mortar") or name.startswith("xbow")):
                continue
            if (u.get("hp") or 0) <= 0 or u["id"] in _SIEGE_DONE:
                continue
            if not any(tiles(u, t) <= SIEGE_RANGE for t in towers):
                continue
            if any(tiles(u, t) <= SIEGE_NEAR for t in troops):
                continue
            todo.append(u)
        if not todo:
            return None
        target = min(todo, key=lambda u: min(tiles(u, t) for t in towers))
        me = json.loads(b.state_json())["players"][position.BLUE_SIM]
        names = list(pos.cat)
        hand = [names[c] for c in me["hand"]][:4]
        real = (req["state"]["players"].get(str(cycle.BLUE)) or {})
        elixir = float(real.get("elixir") or 0)
        real_hand = [cycle.base_name(c) for c in (req["blue"].get("hand") or [])]
        C = position.C
        best = None
        for slot, card in enumerate(hand):
            row = pos.cat_rows[names.index(card)]
            cost = float(me["hand_costs"][slot])
            if (row[C.index("card_kind")] != "TROOP" or row[C.index("flying")] or (row[C.index("count")] or 1) != 1
                    or (row[C.index("hitpoints")] or 0) < SIEGE_TANK_HP or cost > SIEGE_MAX_COST or cost > elixir or card not in real_hand):
                continue
            if best is None or cost < best[1]:
                best = (slot, cost, card)
        if best is None:
            return None
        if target["y"] >= 16000 or best[2] == "Miner":
            x, y = float(target["x"]), float(target["y"])
        else:
            x, y = (3500.0 if target["x"] < 9000 else 14500.0), 17500.0
        _SIEGE_DONE[target["id"]] = ms
        labels = list(getattr(pos, "blue_labels", []))
        shown = labels + hand[len(labels):]
        what = target.get("unit") or target.get("name")
        return best[0], x, y, f"{best[2]} sent at the {what} that reaches our tower", shown[best[0]], shown
    except Exception:
        if os.environ.get("FISH_DEBUG"):
            raise
        return None


TOWER_CARDS = {"GoblinBarrel": 3.5, "Graveyard": 4.5}


def standing_tower_side(card, x, y, state):
    reach = TOWER_CARDS.get(card)
    if reach is None:
        return x, y, False
    import cycle
    foes = [(u["x"], u["y"]) for u in state.get("units") or []
            if u.get("team") == cycle.RED and u.get("kind") in ("princess_tower", "king_tower") and (u.get("hp") or 0) > 0]
    if not foes:
        return x, y, False

    def near(px):
        return min(math.hypot(px - tx, y - ty) for tx, ty in foes) / 1000.0

    if near(x) > reach and near(18000 - x) <= reach:
        return 18000.0 - x, y, True
    return x, y, False


BARREL_SPEED = 7.7
BARREL_ROLL_MS = 2000
BARREL_SPELL_MS = 1400


def barrel_wait_ms(state, x, y, rolls):
    best = None
    for u in state.get("units", []):
        if u.get("kind") != "projectile" or u.get("team") != 0 or "GoblinBarrel" not in (u.get("unit") or ""):
            continue
        if u["unit"].endswith("_Decoy"):
            continue
        if u.get("aim_x") is None or abs(u["aim_x"] - x) > 3500 or abs(u["aim_y"] - y) > 4500:
            continue
        left = math.hypot(u["aim_x"] - u["x"], u["aim_y"] - u["y"]) / BARREL_SPEED
        best = left if best is None else min(best, left)
    if best is None:
        return 0
    return max(0, int(best - (BARREL_ROLL_MS if rolls else BARREL_SPELL_MS)))


BUILDING_REGISTER_MS = 1000
BUILDING_SOON_MS = 5000


def old_building_wait_ms(state, x, y, kinds):
    wait = 0
    for u in state.get("units", []):
        if u.get("kind") != "unit" or u.get("team") != 1:
            continue
        card = (u.get("name") or "").replace("_EV1", "").replace("_hero", "")
        own = (u.get("unit") or "").replace("_EV1", "")
        if kinds.get(card) != "BUILDING" or own != card:
            continue
        if abs(u["x"] - x) >= 3000 or abs(u["y"] - y) >= 3000:
            continue
        hp, mx, age = u.get("hp") or 0, u.get("max_hp") or 0, u.get("age_ms") or 0
        if hp <= 0 or mx <= hp or age <= 0:
            continue
        left = hp * age / (mx - hp)
        if left <= BUILDING_SOON_MS:
            wait = max(wait, int(left - BUILDING_REGISTER_MS))
    return max(0, wait)


def only_decoy(state, x, y):
    decoy = real = False
    for u in state.get("units", []):
        if u.get("team") != 0:
            continue
        own = u.get("unit") or ""
        if u.get("kind") == "projectile":
            if "GoblinBarrel" not in own or u.get("aim_x") is None:
                continue
            ux, uy = u["aim_x"], u["aim_y"]
        elif u.get("kind") == "unit":
            ux, uy = u["x"], u["y"]
        else:
            continue
        fake = own.endswith("_Decoy") or own == "GoblinDummy"
        if not fake and u.get("kind") == "unit":
            if (ux < 9000) == (x < 9000) and abs(uy - y) <= 10000:
                real = True
            continue
        if abs(ux - x) > 3500 or abs(uy - y) > 4500:
            continue
        if fake:
            decoy = True
        else:
            real = True
    return decoy and not real


def _wait(ms, t0, why):
    return {"ms": ms, "took": round(time.time() - t0, 2), "best": None, "plan": [], "score": 0, "per_card": [],
            "moves": 1, "hand": [], "lead": 0.0, "late": 0.0, "red_replies": [], "error": None, "note": why}


if __name__ == "__main__":
    try:
        main()
    finally:
        os._exit(0)
