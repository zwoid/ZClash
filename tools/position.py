import json
import os
import re
import sys
from collections import Counter, namedtuple
from pathlib import Path

import royalesim

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cycle
import sim_bridge

ROOT = Path(__file__).resolve().parent.parent
T = 18000
BLUE_SIM, RED_SIM = 0, 1
FILLER = ["Skeletons", "IceSpirits", "Bats", "FireSpirits", "Zap", "Log", "Snowball", "ElectroSpirit"]
HAND = royalesim.HAND_SIZE
BUTTONS = royalesim.ABILITY_BUTTONS
OK = 0
E = royalesim.ENTITY_FIELDS
I_UID, I_TEAM, I_KIND, I_X, I_Y, I_HP, I_MAX, I_DEPLOY, I_FLAGS, I_MOUNT, I_TYPE = (
    E.index(k) for k in ("uid", "team", "kind", "x", "y", "hp", "max_hp", "deploy_ticks", "status_flags",
                         "mount_uid", "unit_type"))
C = royalesim.CATALOGUE_FIELDS
C_COST, C_COUNT, C_KIND, C_HERO, C_EVO = (C.index(k) for k in ("elixir", "count", "card_kind", "hero", "evo_cycle"))


def tile(x, y):
    return x * T + T // 2, y * T + T // 2


def _new_battle():
    return sim_bridge.new_battle()

RARITY_FLOOR = {"Common": 1, "Rare": 3, "Epic": 6, "Legendary": 9, "Champion": 11}
_FLOORS = None


def _min_levels():
    global _FLOORS
    if _FLOORS is None:
        f = ROOT / "gamedata" / "cards.json"
        _FLOORS = {c["name"]: RARITY_FLOOR.get(c.get("rarity"), 1) for c in json.loads(f.read_text()).values()}
    return _FLOORS

TABLES_VERSION = 5
FORM_PREMIUM = 1.3
DEATH_SHARE = 0.35
SPAWNED_VALUE = 0.5
DEPLOY_TICKS = 20
SAME_UNIT = {"Goblin": "Goblin_Stab"}
FORM_TAILS = ("_", "Hero", "Dig", "NoRespawn")
_TABLES = None


def _entities(b):
    return json.loads(b.state_json())["entities"]


def _make_tables(b, types):
    rows = json.loads(b.catalogue_json())
    names = [r[0] for r in rows]
    fill = [names.index(n) for n in FILLER[:8]]
    towers = [[4000, 3000, 3000], [4000, 3000, 3000]]
    val, deploy = {}, {}

    def mine(include_riders=False):
        return [e for e in _entities(b) if e[I_KIND] in (0, 1) and e[I_TEAM] == 0
                and (include_riders or e[I_MOUNT] < 0)]

    for cid, r in enumerate(rows):
        cost, count = r[C_COST] or 0, r[C_COUNT] or 1
        if r[C_KIND] == "SPELL" or not cost:
            continue
        try:
            b.reset(0, [fill, fill], 0, 100, [5000, 5000], towers, [(0, cid, 9000 * 18, 8000 * 18, -1)])
        except Exception:
            continue
        ents = []
        for _ in range(41):
            ents = sorted(mine(), key=lambda e: e[I_UID])
            if len(ents) >= count:
                break
            b.step([], 1)
        for e in ents[:count]:
            val[e[I_TYPE]] = min(val.get(e[I_TYPE], 99), cost / count)
    for cid, r in enumerate(rows):
        cost, count = r[C_COST] or 0, r[C_COUNT] or 1
        if r[C_KIND] == "SPELL" or not cost:
            continue
        for form in [0] + ([1] if r[C_EVO] else []) + ([2] if r[C_HERO] else []):
            deck = [cid] + [c for c in fill if c != cid][:7]
            kw = {}
            if form:
                kw["forms"] = [[form] + [0] * 7, []]
                if form == 1:
                    kw["evo_counts"] = [[r[C_EVO]] + [0] * 7, []]
            try:
                b.reset(0, [deck, fill], 0, 2400, [10000, 5000], towers, [], **kw)
                if b.step([(0, 0, *tile(9, 8))], 1)[0][1] != OK:
                    continue
            except Exception:
                continue
            for e in mine(True):
                deploy.setdefault(types[e[I_TYPE]], e[I_DEPLOY] + 1)
            ents = []
            for _ in range(45):
                ents = mine()
                if len(ents) >= count:
                    break
                b.step([], 1)
            for e in ents:
                v = cost / max(count, len(ents)) * (FORM_PREMIUM if form == 1 else 1.0)
                val[e[I_TYPE]] = min(val.get(e[I_TYPE], 99), v)
    for same, as_ in SAME_UNIT.items():
        if same in types and as_ in types and types.index(as_) in val:
            val[types.index(same)] = val[types.index(as_)]
    done = set()
    for _ in range(3):
        new = {}
        for ty, v in list(val.items()):
            if ty in done:
                continue
            done.add(ty)
            try:
                if b.unit_spawn_kind(types[ty], 0) not in ("stands", "fresh"):
                    continue
                b.reset(0, [fill, fill], 0, 2400, [0, 0], towers, [],
                        unit_spawns=[(types[ty], 0, *tile(3, 21), 1, 11, 0)])
            except Exception:
                continue
            ents, left = mine(), Counter()
            if not ents:
                continue
            first = min(e[I_UID] for e in ents)
            for _ in range(40):
                b.step([], 3)
                ents = mine()
                if not any(e[I_UID] == first for e in ents):
                    for k, n in Counter(e[I_TYPE] for e in ents).items():
                        left[k] = max(left[k], n)
                    if ents:
                        break
            for k in left:
                if k not in val:
                    new[k] = min(new.get(k, 99), DEATH_SHARE * v / sum(left.values()))
        val.update(new)
        if not new:
            break
    out = {types[k]: round(v, 3) for k, v in val.items()}
    for name in types:
        low = name.lower()
        if name not in out and ("bomb" in low or "dummy" in low or "aeo" in low):
            out[name] = 0.0
    for _ in range(2):
        priced = sorted(((n, v) for n, v in out.items() if v > 0), key=lambda kv: -len(kv[0]))
        for name in types:
            if name in out:
                continue
            hit = next((v for n, v in priced if name.endswith(n)), None)
            if hit is None:
                hit = next((v for n, v in priced if name.startswith(n) and name[len(n):].startswith(FORM_TAILS)), None)
            if hit is not None:
                out[name] = hit
    for name in types:
        out.setdefault(name, SPAWNED_VALUE)
    return out, deploy


def sim_tables():
    global _TABLES
    if _TABLES is not None:
        return _TABLES
    b = _new_battle()
    types = json.loads(b.unit_types_json())
    key = f"{TABLES_VERSION}|{getattr(royalesim, '__version__', '?')}|{b.card_table()}|{len(types)}"
    f = ROOT / "gamedata" / "sim_tables.json"
    data = None
    try:
        data = json.loads(f.read_text())
        if data.get("key") != key:
            data = None
    except (OSError, ValueError):
        data = None
    if data is None:
        value, deploy = _make_tables(b, types)
        data = {"key": key, "value": value, "deploy": deploy}
        try:
            tmp = f.with_name(f"{f.name}.{os.getpid()}.tmp")
            tmp.write_text(json.dumps(data, indent=0, sort_keys=True))
            os.replace(tmp, f)
        except OSError:
            pass
    idx = {n: i for i, n in enumerate(types)}
    _TABLES = {"value": {idx[n]: v for n, v in data["value"].items() if n in idx}, "deploy": data["deploy"],
               "names": data["value"]}
    return _TABLES

KING_AWAKE_MS = 60000
FORM_CODE = {"evolved": 1, "hero": 2}
STAND_IN_CARD = {"BarbarianKing": "Pekka"}
FORM_ENDS = ("_EV1", "_hero", "Hero")
ASSUMED_RED = ("Log", "Fireball", "Cannon", "HogRider", "Musketeer", "IceGolemite", "Skeletons", "IceSpirits")
MIRROR_EVO_CYCLE = 2


def _teams(d):
    return {int(k): v for k, v in (d or {}).items()}

_CAT = None


def _catalogue():
    global _CAT
    if _CAT is None:
        b = _new_battle()
        _CAT = ({r[0]: r for r in json.loads(b.catalogue_json())}, set(json.loads(b.unit_types_json())))
    return _CAT


def _stand_ins(state):
    by_name, known = _catalogue()
    units, share, said = [], {}, set()
    for u in state["units"]:
        new = None
        if u["kind"] == "unit":
            own, card = u.get("unit"), cycle.base_name(u.get("name") or "")
            if own:
                if own not in known and own not in sim_bridge.SEVERAL and sim_bridge.UNIT_ALIAS.get(own) not in known:
                    new = STAND_IN_CARD.get(own) or next(
                        (own[:-len(t)] for t in FORM_ENDS if own.endswith(t) and own[:-len(t)] in known), None)
            elif card in STAND_IN_CARD:
                new = STAND_IN_CARD[card]
            elif card in by_name and ((u.get("evolved") and not by_name[card][C_EVO])
                                      or (u.get("hero") and not by_name[card][C_HERO])):
                new = card
        if new is None:
            units.append(u)
            continue
        hp, top = u.get("hp"), u.get("max_hp")
        where = (sim_bridge.sim_team(u["team"]),) + tuple(sim_bridge.to_sim(u["x"], u["y"]))
        share[where] = min(1.0, hp / top) if hp is not None and top else 1.0
        said.add(f"{u.get('unit') or u.get('name')} loaded as {new}: the simulator does not have it")
        units.append(dict(u, unit=new if u.get("unit") else None, name=new, evolved=False, hero=False, hp=None))
    if not said:
        return state, {}, []
    return dict(state, units=units), share, sorted(said)

_MAX_HP = {}


def _max_hp(b, cat, unit, level):
    key = (unit, level)
    if key not in _MAX_HP:
        fill = [cat.index(n) for n in FILLER[:8]]
        try:
            b.reset(0, [fill, fill], 0, 0, [0, 0], [[4000, 3000, 3000], [4000, 3000, 3000]], [],
                    unit_spawns=[(unit, 0, *tile(9, 8), -1, level, 0)])
            _MAX_HP[key] = max((e[I_MAX] for e in _entities(b) if e[I_KIND] in (0, 1) and e[I_TEAM] == 0), default=0)
        except Exception:
            _MAX_HP[key] = 0
    return _MAX_HP[key]


def _mirror_plays(cards, states, plays, recorded=None):
    if not states or not plays:
        return {}
    ids = {int(k) for k, c in cards.items() if cycle.base_name(c.get("name") or "") == "Mirror"}
    owners = {t for t in (cycle.BLUE, cycle.RED)
              if ids & set(states[-1]["players"].get(str(t), {}).get("cards_seen") or [])}
    if "Mirror" in (cycle.recorded_deck(states) if recorded is None else recorded):
        owners.add(cycle.BLUE)
    owners |= {p["team"] for p in plays if p["card"] == "Mirror"}
    if not owners:
        return {}
    spent, prev = {}, None
    for s in states:
        if prev is not None:
            for t in owners:
                p0, p1 = prev["players"][str(t)], s["players"][str(t)]
                if p1["cards_played"] - p0["cards_played"] == 1:
                    spent[(t, s["battle_ms"])] = round(p1["elixir_spent"] - p0["elixir_spent"])
        prev = s
    out, last = {}, {}
    for i, p in enumerate(plays):
        t = p["team"]
        if t not in owners:
            continue
        before = last.get(t)
        if p["card"] == "Mirror":
            out[i] = p.get("form") == "evolved"
        elif before and before[1] is not None and not p.get("sure") and p["card"] in (before[0], "?") \
                and spent.get((t, p["ms"])) == before[1] + 1:
            out[i] = p.get("form") == "evolved"
        elif p["card"] != "?":
            last[t] = (p["card"], p["cost"])
    return out


class Position:
    forms = None
    evo_counts = None
    last_played = None
    first_seen = None

    @classmethod
    def from_live(cls, state, blue, red, levels, tower_level, forms=None, evo_counts=None, last_played=None,
                  first_seen=None):
        self = cls.__new__(cls)
        self.s0, self.ms = state, state["battle_ms"]
        self.blue, self.red = blue, red
        self.levels = {cycle.BLUE: levels.get(cycle.BLUE, {}), cycle.RED: levels.get(cycle.RED, {})}
        self.tower_level = tower_level
        self.forms, self.evo_counts, self.last_played = _teams(forms), _teams(evo_counts), _teams(last_played)
        self.first_seen = {int(k): v for k, v in (first_seen or {}).items()}
        return self

    def __init__(self, dump, ms, cards, states, plays):
        self.s0 = sim_bridge.nearest([s for s in states if not s.get("problems")], ms)
        self.ms = self.s0["battle_ms"]
        trackers = {cycle.BLUE: cycle.Tracker(), cycle.RED: cycle.Tracker()}
        recorded = cycle.recorded_deck(states)
        mirrors = _mirror_plays(cards, states, plays, recorded)
        blue_deck = []
        for i, p in enumerate(plays):
            card = "Mirror" if i in mirrors else p["card"]
            if p["team"] == cycle.BLUE and card != "?" and card not in blue_deck:
                blue_deck.append(card)
        for c in recorded:
            if c not in blue_deck:
                blue_deck.append(c)
        if len(blue_deck) == 8:
            trackers[cycle.BLUE].deck = blue_deck
        self.forms = {cycle.BLUE: {}, cycle.RED: {}}
        self.evo_counts = {cycle.BLUE: {}, cycle.RED: {}}
        self.last_played = {cycle.BLUE: None, cycle.RED: None}
        for i, p in enumerate(plays):
            if p["team"] != cycle.BLUE and p["ms"] > self.ms:
                continue
            if i in mirrors:
                if mirrors[i]:
                    self.forms[p["team"]]["Mirror"] = 1
            elif p.get("form") in FORM_CODE and p["card"] != "?":
                self.forms[p["team"]][p["card"]] = FORM_CODE[p["form"]]
        for i, p in enumerate(plays):
            if p["ms"] > self.ms:
                continue
            team, counts = p["team"], self.evo_counts[p["team"]]
            if i in mirrors:
                trackers[team].play("Mirror")
                n = counts.get("Mirror", 0)
                counts["Mirror"] = 0 if mirrors[i] or n >= MIRROR_EVO_CYCLE else n + 1
                continue
            trackers[team].play(p["card"])
            if self.forms[team].get(p["card"]) == 1:
                counts[p["card"]] = 0 if p.get("form") == "evolved" else counts.get(p["card"], 0) + 1
            if p["card"] not in ("?", "Mirror"):
                self.last_played[team] = p["card"]
        self.blue, self.red = trackers[cycle.BLUE].view(), trackers[cycle.RED].view()
        self.blue = cycle.read_view(self.s0, self.blue, blue_deck if len(blue_deck) == 8 else ())
        self.levels = {cycle.BLUE: {}, cycle.RED: {}}
        deploying = {u["id"] for u in self.s0["units"] if u["kind"] == "unit" and u.get("age_ms") == 0}
        self.first_seen = {}
        for s in states:
            for u in s["units"]:
                if u["kind"] in ("unit", "projectile", "area_effect") and u["name"] and u["card"] > 0 \
                        and 1 <= (u.get("level") or 0) <= 16:
                    if u["team"] == cycle.BLUE or s["battle_ms"] <= self.ms:
                        self.levels[u["team"]].setdefault(cycle.base_name(u["name"]), u["level"])
                if u["id"] in deploying and s["battle_ms"] <= self.ms:
                    self.first_seen[u["id"]] = min(self.first_seen.get(u["id"], s["battle_ms"]), s["battle_ms"])
        self.tower_level = {u["team"]: u["level"] for u in self.s0["units"] if u["kind"] == "king_tower"}
        for x in self.s0["players"].get("1", {}).get("deck") or []:
            self.levels[cycle.BLUE][x["card"]] = x["level"]

    def _form(self, team, card, rows, cat, shown):
        f = ((self.forms or {}).get(team) or {}).get(card) or shown.get(team, {}).get(card, 0)
        row = rows[cat.index(card)]
        return f if (f == 1 and row[C_EVO]) or (f == 2 and row[C_HERO]) else 0

    ROLL_TICKS = {"Log": 70, "BarbLog": 40}
    ROLL_HALF = {"Log": 2.3, "BarbLog": 1.7}

    def _press_through(self, b, cat, made, notes):
        args, kw = self.reset_call
        types = json.loads(b.unit_types_json())
        try:
            players = json.loads(b.state_json())["players"]
            elixir, cmds, want, used, pressed = list(args[4]), [], [], set(), set()
            for sp in made:
                if (sp[1], sp[0].split("_")[0]) in pressed:
                    want.append((sp[1], sp[0]))
                    continue
                rows = players[sp[1]]["abilities"]
                ready = [k for k, r in enumerate(rows) if r and r[0] and (sp[1], k) not in used]
                mine = [k for k in ready if 0 <= rows[k][3] < len(cat) and sp[0].startswith(cat[rows[k][3]])]
                if not (mine or ready):
                    notes.append(f"{sp[0]} left out: its hero is not on the board to make it")
                    continue
                k = (mine or ready)[0]
                used.add((sp[1], k))
                pressed.add((sp[1], sp[0].split("_")[0]))
                cmds.append((sp[1], HAND + k, 0, 0))
                want.append((sp[1], sp[0]))
                elixir[sp[1]] = min(10000, elixir[sp[1]] + int(rows[k][2]) * 1000)
            if not cmds:
                return 0
            b.reset(*(tuple(args[:4]) + (elixir,) + tuple(args[5:])), **kw)
            res = b.step(cmds, 1)
            if any(r[1] != 0 for r in res or []):
                raise RuntimeError(f"the press was refused ({[r[1] for r in res]})")
            for n in range(1, 33):
                ents = json.loads(b.state_json())["entities"]
                if all(any(e[I_TEAM] == t and types[e[I_TYPE]] == name for e in ents) for t, name in want):
                    notes.append(f"{sorted({w[1] for w in want})} made by pressing the ability in the simulator "
                                 f"({n * 50} ms ahead)")
                    return n
                b.step([], 1)
            raise RuntimeError("the unit did not appear")
        except Exception as e:
            b.reset(*args, **kw)
            notes.append(f"{sorted({sp[0] for sp in made})} left out: {str(e)[:120]}")
            return 0

    def _roll_through(self, b, cat, call, rolls, notes):
        args, kw = call
        spawns = list(kw["unit_spawns"])
        dticks = list(kw.get("unit_deploy_ticks") or [0] * len(spawns))
        types = json.loads(b.unit_types_json())
        said = []
        try:
            for name, team, x, y, ax, ay, level, rolling in rolls:
                half = self.ROLL_HALF.get(name, 2.3) * T
                if ay is not None and not rolling:
                    x, y = ax, ay
                    lo, hi = y - 11 * T, y + 11 * T
                elif ay is not None:
                    lo, hi = min(y, ay) - T, max(y, ay) + T
                else:
                    lo, hi = y - 11 * T, y + 11 * T
                idx = [i for i, sp in enumerate(spawns)
                       if sp is not None and sp[1] != team and abs(sp[2] - x) <= half and lo <= sp[3] <= hi]
                decks = [list(d) for d in args[1]]
                cid, d = cat.index(name), decks[team]
                if cid in d:
                    d[d.index(cid)] = d[0]
                d[0] = cid
                levels = [list(v) for v in kw["levels"]]
                if level:
                    levels[team][0] = level
                elixir = list(args[4])
                elixir[team] = 10000
                sargs = (args[0], decks, args[2], args[3], elixir, args[5], args[6])
                skw = dict(levels=levels, tower_levels=kw["tower_levels"], king_levels=kw["king_levels"],
                           unit_spawns=[spawns[i] for i in idx] or None)
                px, py = x // T * T + T // 2, y // T * T + T // 2
                ticks = self.ROLL_TICKS.get(name, 70)

                def run(play):
                    b.reset(*sargs, **skw)
                    first = {e[I_UID]: e for e in _entities(b)}
                    res = b.step([(team, 0, px, py)] if play else [], 1)
                    if play and res and res[0][1] != OK:
                        raise ValueError(f"the simulator refused the {name} there (reason {res[0][1]})")
                    track, last = [], first
                    for _ in range(ticks // 2):
                        b.step([], 2)
                        last = {e[I_UID]: e for e in _entities(b)}
                        track.append({k: e[I_HP] or 0 for k, e in last.items()})
                    return first, track, last
                first, plain_t, plain = run(False)
                _, rolled_t, rolled = run(True)
                hit = gone = 0
                for i in idx:
                    sp = spawns[i]
                    uid = next((k for k, e in first.items() if e[I_TEAM] == sp[1] and (e[I_X], e[I_Y]) == (sp[2], sp[3])), None)
                    if uid is None:
                        continue
                    was = sp[4] if sp[4] and sp[4] > 0 else first[uid][I_HP]
                    lost = max((p.get(uid, 0) - r.get(uid, 0) for p, r in zip(plain_t, rolled_t)), default=0)
                    if lost <= 0:
                        continue
                    hit += 1
                    if was - lost <= 0:
                        spawns[i] = None
                        gone += 1
                    else:
                        spawns[i] = tuple(sp[:4]) + (int(was - lost),) + tuple(sp[5:])
                born = [e for k, e in rolled.items() if k not in first and k not in plain and e[I_TEAM] == team
                        and e[I_HP] and e[I_HP] > 0 and 0 <= e[I_TYPE] < len(types)]
                for e in born[:1]:
                    spawns.append((types[e[I_TYPE]], team, e[I_X], e[I_Y], -1, level or -1, 0))
                    dticks.append(0)
                said.append(f"{name} on its way: {hit} troop(s) hit ahead of time, {gone} of them removed"
                            + (f", its {types[born[0][I_TYPE]]} put down" if born else ""))
            keep = [i for i, sp in enumerate(spawns) if sp is not None]
            kw2 = dict(kw, unit_spawns=[spawns[i] for i in keep])
            if any(dticks[i] for i in keep):
                kw2["unit_deploy_ticks"] = [dticks[i] for i in keep]
            else:
                kw2.pop("unit_deploy_ticks", None)
            b.reset(*args, **kw2)
            notes.extend(said)
            return (args, kw2)
        except Exception as e:
            b.reset(*args, **kw)
            notes.append(f"a rolling spell was left out: {str(e)[:140]}")
            return call

    def build(self, battle=None):
        state, share, said = _stand_ins(self.s0)
        b, cat, tower_hp, tower_lv, king_lv, spawns, notes = sim_bridge.build(state, battle=battle)
        notes += said
        rows = json.loads(b.catalogue_json())
        for i, sp in enumerate(spawns):
            if share.get(tuple(sp[1:4]), 1.0) < 1.0:
                top = _max_hp(b, cat, sp[0], sp[5])
                if top:
                    spawns[i] = tuple(sp[:4]) + (max(1, round(share[tuple(sp[1:4])] * top)),) + tuple(sp[5:])
        if self.blue["plays"] < 4:
            raise SystemExit(f"Blue's hand is not determined at {self.ms} ms yet ({self.blue['plays']} plays)")
        floor = _min_levels()

        def level(team, c):
            return max(self.levels[team].get(c, self.tower_level.get(team, 11)), floor.get(c, 1))
        shown = {cycle.BLUE: {}, cycle.RED: {}}
        for u in self.s0["units"]:
            if u["kind"] == "unit" and u.get("name") and (u.get("evolved") or u.get("hero")):
                shown[u["team"]].setdefault(cycle.base_name(u["name"]), 1 if u.get("evolved") else 2)

        def entry(team, c, in_hand):
            counts = (self.evo_counts or {}).get(team) or {}
            if c == "Mirror" and in_hand:
                target = (self.last_played or {}).get(team)
                sim = STAND_IN_CARD.get(target, target)
                if not target or sim not in cat or sim == "Mirror":
                    return None
                cyc = rows[cat.index(sim)][C_EVO] if sim == target else 0
                evolved = bool(cyc) and ((self.forms or {}).get(team) or {}).get("Mirror") == 1 \
                    and counts.get("Mirror", 0) >= MIRROR_EVO_CYCLE
                return [sim, "Mirror", 1 if evolved else 0, cyc if evolved else 0, level(team, target) + 1, 1]
            sim = STAND_IN_CARD.get(c, c)
            if sim not in cat:
                return None
            form = self._form(team, c, rows, cat, shown) if sim == c else 0
            return [sim, c, form, min(counts.get(c, 0), rows[cat.index(sim)][C_EVO]) if form == 1 else 0,
                    level(team, c), 0]

        def side(team, view, known, assumed=()):
            hand = [e for e in (entry(team, c, True) for c in (view.get("hand", []) if known else [])) if e]
            queue = [e for e in (entry(team, c, False) for c in (view["queue"] if known else [])) if e]
            if assumed and len(hand) < HAND:
                have = {e[0] for e in hand + queue}
                more = [[c, c + "?", 0, 0, level(team, c), 0] for c in assumed if c in cat and c not in have]
                hand += more[: HAND - len(hand)]
            for e in [e for e in hand if e[1] == "Mirror"]:
                twins = [q for q in hand + queue if q is not e and q[0] == e[0]]
                if any(q[2] == 2 for q in twins):
                    hand.remove(e)
                    notes.append(f"Mirror in hand left out: the simulator cannot hold a second {e[0]}, a hero card")
                    continue
                for q in twins:
                    q[3] = e[3]
            used = {e[0] for e in hand + queue}
            fill = [[c, None, 0, 0, level(team, c), 0] for c in FILLER if c not in used]
            deck = hand + fill[: 4 - len(hand)]
            deck += queue + [f for f in fill if f not in deck][: 4 - len(queue)]
            return deck, len(hand)
        b_deck, n_blue = side(cycle.BLUE, self.blue, True)
        r_deck, n_red = side(cycle.RED, self.red, self.red["plays"] >= 4, ASSUMED_RED)
        shown_names = [e[1] for e in b_deck if e[1]]
        self.blue_missing = [c for c in self.blue["hand"] + self.blue["queue"] if c not in shown_names]
        self.blue_slots = list(range(n_blue))
        self.blue_labels = [e[1] for e in b_deck[:n_blue]]
        self.red_slots = list(range(n_red))
        self.red_hand_names = [e[1] for e in r_deck[:n_red]]
        self.blue_deck_names = [e[0] for e in b_deck]
        self.extra_cost = [[e[5] for e in b_deck[:HAND]], [e[5] for e in r_deck[:HAND]]]
        for e in b_deck[:n_blue] + r_deck[:n_red]:
            if e[1] != e[0] and e[1] != e[0] + "?":
                notes.append(f"{e[1]} in hand played as {e[0]}" + (" (evolved)" if e[2] == 1 and e[1] == "Mirror" else ""))
        elixir = [int(self.s0["players"]["1"]["elixir"] * 1000), int(self.s0["players"]["0"]["elixir"] * 1000)]
        decks = {cycle.BLUE: b_deck, cycle.RED: r_deck}
        forms = {team: [e[2] for e in deck] for team, deck in decks.items()}
        evo = {team: [e[3] for e in deck] for team, deck in decks.items()}
        wake = [-1, -1]
        for u in self.s0["units"]:
            if u["kind"] == "king_tower" and u.get("max_hp") and (u.get("hp") or 0) < u["max_hp"]:
                wake[sim_bridge.sim_team(u["team"])] = KING_AWAKE_MS
        for st in (BLUE_SIM, RED_SIM):
            if tower_hp[st][1] <= 0 or tower_hp[st][2] <= 0:
                wake[st] = KING_AWAKE_MS
        mirror = [cat.index(c) if c in cat else -1
                  for c in ((self.last_played or {}).get(cycle.BLUE), (self.last_played or {}).get(cycle.RED))]
        dep = sim_tables()["deploy"]
        by_place = {(sim_bridge.sim_team(u["team"]),) + tuple(sim_bridge.to_sim(u["x"], u["y"])): u
                    for u in self.s0["units"] if u["kind"] == "unit"}
        seen = self.first_seen or {}
        units = []
        for sp in spawns:
            u, left = by_place.get((sp[1], sp[2], sp[3])), 0
            if u is not None and u.get("age_ms") == 0:
                total = dep.get(sp[0], DEPLOY_TICKS)
                gone = (self.ms - seen[u["id"]]) // 50 if u["id"] in seen else total // 2
                left = max(1, total - gone)
            units.append([sp, left])
        self.deploying = sum(1 for _, left in units if left)
        made_by_press, rest = [], []
        for u in units:
            try:
                kind = b.unit_spawn_kind(u[0][0], 0)
            except Exception:
                kind = None
            (made_by_press if kind == "by_press" else rest).append(u)
        for team, base in sorted({(u[0][1], u[0][0].split("_")[0]) for u in made_by_press}):
            if any(r[0][0] == base and r[0][1] == team for r in rest):
                continue
            try:
                if b.unit_spawn_kind(base, 0) == "by_press":
                    continue
            except Exception:
                continue
            same = [u for u in made_by_press if u[0][1] == team and u[0][0].split("_")[0] == base]
            lead = next((u for u in same if u[0][0].endswith("_Walking")), same[0])
            rest.append([(base,) + tuple(lead[0][1:]), 0])
            notes.append(f"{base} put back for the simulator to press its ability ({', '.join(sorted(u[0][0] for u in same))})")
        units = rest

        flying, rolling = sim_bridge.spells_in_flight(self.s0, cat, b)
        self.incoming = [(sp[5], sp[6]) for sp in flying if sp[2] == RED_SIM]
        extras = {"forms": [forms[cycle.BLUE], forms[cycle.RED]], "evo_counts": [evo[cycle.BLUE], evo[cycle.RED]],
                  "king_wake_ms": wake, "last_played": mirror, "unit_deploy_ticks": True}
        hint = {"forms": ("forms", "loadable"), "evo_counts": ("evo_counts",), "king_wake_ms": ("king_wake_ms",),
                "last_played": ("last_played",), "unit_deploy_ticks": ("unit_deploy_ticks", "deploy time", "deploy tick")}
        for _ in range(len(units) + 12):
            try:
                kw = dict(levels=[[e[4] for e in b_deck], [e[4] for e in r_deck]],
                          tower_levels=tower_lv, king_levels=king_lv, unit_spawns=[u[0] for u in units],
                          spells_in_flight=list(flying) or None)
                for k, v in extras.items():
                    if k == "unit_deploy_ticks":
                        if any(left for _, left in units):
                            kw[k] = [left for _, left in units]
                    else:
                        kw[k] = v
                call = ((0, [[cat.index(e[0]) for e in b_deck], [cat.index(e[0]) for e in r_deck]], 0,
                         self.ms // 50, elixir, tower_hp, []), kw)
                b.reset(*call[0], **call[1])
                rolls = sim_bridge.rolling_spells(self.s0, cat, b)
                if rolls:
                    call = self._roll_through(b, cat, call, rolls, notes)
                self.reset_call = call
                break
            except Exception as e:
                msg = str(e)
                if flying and "flight" in msg:
                    notes.append(f"spells in flight left out: {e}")
                    flying = []
                    continue
                m = re.search(r"spawn (\S+) at \((-?\d+), (-?\d+)\)", msg)
                m2 = re.search(r"unit spawn (\S+): names several records \(([^)]*)\)", msg)
                if m2:
                    first = m2.group(2).split(",")[0].strip()
                    for u in units:
                        if u[0][0] == m2.group(1):
                            u[0] = (first,) + tuple(u[0][1:])
                    notes.append(f"{m2.group(1)} loaded as {first}")
                    continue
                idx = next((i for i, u in enumerate(units)
                            if m and (int(u[0][2]), int(u[0][3])) == (int(m.group(2)), int(m.group(3)))), None)
                if idx is not None:
                    sp = units[idx][0]
                    lane = (3500 if sp[2] < 9000 * sim_bridge.MT else 14500) * sim_bridge.MT
                    if sp[2] != lane:
                        units[idx][0] = (sp[0], sp[1], lane) + tuple(sp[3:])
                        notes.append(f"{sp[0]} moved onto the bridge for the simulator")
                    else:
                        del units[idx]
                        notes.append(f"{sp[0]} left out: the simulator refused its position")
                    continue
                low = msg.lower()
                drop = next((k for k in extras if any(h in low for h in hint[k])
                             and (k != "unit_deploy_ticks" or any(left for _, left in units))), None)
                if drop == "unit_deploy_ticks":
                    named = [u for u in units if u[1] and u[0][0] in msg]
                    for u in (named or units):
                        u[1] = 0
                    notes.append("deploy time left out for " + (", ".join(sorted({u[0][0] for u in named})) if named
                                                                else "every troop") + f": {msg[:120]}")
                    continue
                if drop:
                    del extras[drop]
                    notes.append(f"{drop} left out: {msg[:160]}")
                    continue
                m3 = re.search(r"unit spawn (\S+?):", msg)
                named = {u[0][0] for u in units if u[0][0] == m3.group(1)} if m3 else set()
                named = named or {u[0][0] for u in units if u[0][0] in msg}
                if named:
                    units = [u for u in units if u[0][0] not in named]
                    notes.append(f"left out, the simulator cannot place them: {sorted(named)} ({msg[:200]})")
                    continue
                if len(extras) > 0:
                    k = next(iter(extras))
                    del extras[k]
                    notes.append(f"{k} left out: {msg[:160]}")
                    continue
                raise
        else:
            raise SystemExit(f"the simulator refused the position at {self.ms} ms")
        self.advanced = 0
        if made_by_press:
            self.advanced = self._press_through(b, cat, [u[0] for u in made_by_press], notes)
        held = json.loads(b.state_json())["players"]
        for st, deck, who in ((BLUE_SIM, b_deck, "Blue"), (RED_SIM, r_deck, "Red")):
            if list(held[st]["hand"]) != [cat.index(e[0]) for e in deck[:HAND]]:
                notes.append(f"the simulator holds another hand for {who} than the one handed to it: "
                             f"{[cat[c] for c in held[st]['hand']]}")
        self.cat_rows = rows
        self.cat = cat
        self.notes = notes
        self.sim_forms = extras.get("forms") or [[0] * 8, [0] * 8]
        return b


def _parts(pos):
    return {"state": pos.s0, "blue": pos.blue, "red": pos.red,
            "levels": {str(k): v for k, v in pos.levels.items()},
            "tower_level": {str(k): v for k, v in pos.tower_level.items()},
            "forms": {str(k): v for k, v in (pos.forms or {}).items()},
            "evo_counts": {str(k): v for k, v in (pos.evo_counts or {}).items()},
            "last_played": {str(k): v for k, v in (pos.last_played or {}).items()},
            "first_seen": {str(k): v for k, v in (pos.first_seen or {}).items()}}


def _from_parts(parts):
    return Position.from_live(parts["state"], parts["blue"], parts["red"],
                              {int(k): v for k, v in parts["levels"].items()},
                              {int(k): v for k, v in parts["tower_level"].items()},
                              parts.get("forms"), parts.get("evo_counts"), parts.get("last_played"),
                              parts.get("first_seen"))
