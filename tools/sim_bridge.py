import argparse
import json
import os
from pathlib import Path

import royalesim

MT = 18
ARENA_H = 32000
UNIT_OF_CARD = {"Goblins": "Goblin", "SpearGoblins": "SpearGoblin",
                "Skeletons": "Skeleton", "SkeletonArmy": "Skeleton", "Barbarians": "Barbarian", "Bats": "Bat"}


UNIT_ALIAS = {"BarrelGoblin": "Goblin"}


SEVERAL = {"Minion": ("Minions", "MinionHorde")}


def sim_team(t):
    return 1 - t


def to_sim(x, y):
    return x * MT, (ARENA_H - y) * MT


def from_sim(x, y):
    return x / MT, ARENA_H - y / MT


def load_states(dump):
    out = []
    with open(Path(dump) / "state.jsonl", encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            if r.get("type") == "state" and r.get("battle_ms") is not None and not r.get("problems"):
                out.append(r)
    return out


def nearest(states, ms):
    return min(states, key=lambda s: abs(s["battle_ms"] - ms))


TABLE = os.environ.get("ZCLASH_TABLE", "nov")
OVERRIDES = None if TABLE == "default" else {
    "cards.CARD_TABLE": json.dumps("client160635007_20261103"),
    "placement.SPELL_AS_DEPLOY_NO_DEPLOY_CELLS": json.dumps("client16635_can_place_on_buildings")}


def new_battle():
    if OVERRIDES:
        return royalesim.Battle(card_names=None, slot_of_k=[[0, 1, 2], [0, 1, 2]], calibration_overrides=OVERRIDES)
    return royalesim.Battle(card_names=None, slot_of_k=[[0, 1, 2], [0, 1, 2]])


def build(state, seed=0, battle=None):
    b = battle or new_battle()
    cat = [c[0] for c in json.loads(b.catalogue_json())]
    unit_types = set(json.loads(b.unit_types_json()))
    notes = []

    tower_hp = [[0, 0, 0], [0, 0, 0]]
    tower_lv, king_lv = [11, 11], [11, 11]
    spawns, skipped = [], []
    for u in state["units"]:
        st = sim_team(u["team"])
        if u["kind"] in ("king_tower", "princess_tower"):
            if u["kind"] == "king_tower":
                k, king_lv[st] = 0, u["level"]
            else:
                k, tower_lv[st] = (1 if u["x"] < 9000 else 2), u["level"]
            tower_hp[st][k] = max(0, u["hp"] or 0)
        elif u["kind"] == "unit":
            own = u.get("unit")
            name, form = None, 0
            if own in SEVERAL:
                name = u["name"] if u["name"] in SEVERAL[own] else SEVERAL[own][0]
                if u.get("evolved") and name + "_EV1" in unit_types:
                    name += "_EV1"
            elif own:
                parts = own.split("_")
                tail = [p for p in reversed(parts[1:]) if p in unit_types]
                for cand in (own, UNIT_ALIAS.get(own), tail[0] if tail else None):
                    if cand and cand in unit_types:
                        name = cand
                        break
                if name is None:
                    skipped.append(own)
                    continue
            else:
                name = UNIT_OF_CARD.get(u["name"], u["name"])
                form = 1 if u.get("evolved") else 2 if u.get("hero") else 0
            if name not in unit_types and name not in cat:
                skipped.append(own or u["name"] or str(u["card"]))
                continue
            x, y = to_sim(u["x"], u["y"])
            spawns.append((name, st, x, y, u["hp"] if u["hp"] is not None else -1, u["level"], form))
    if skipped:
        notes.append(f"units the simulator has no record for (left out): {sorted(set(skipped))}")
    n_other = sum(1 for u in state["units"] if u["kind"] in ("projectile", "area_effect", "other")
                  and not (u["kind"] == "projectile" and u.get("aim_x") is not None and u.get("card", 0) // 1000000 == 28))
    if n_other:
        notes.append(f"{n_other} projectiles/spell effects in flight were left out")

    decks = []
    for dump_team in ("1", "0"):
        seen = state["players"][dump_team].get("cards_seen", [])
        ids = []
        for c in seen:
            base = c % 1000000
            table = c // 1000000
            ids.append((table, base))
        decks.append(ids)
    return b, cat, tower_hp, tower_lv, king_lv, spawns, notes


def spells_in_flight(state, cat, b):
    out, left = [], []
    for u in state["units"]:
        if u["kind"] != "projectile" or u.get("aim_x") is None or u.get("card", 0) // 1000000 not in (28, 13, 203):
            continue
        name = (u.get("name") or "").replace("_EV1", "").replace("_hero", "")
        if name not in cat:
            continue
        own = u.get("unit") or ""
        form = (3 if own.endswith("_Decoy") else
                1 if u.get("evolved") or "_EV1" in own or (u.get("name") or "").endswith("_EV1") else 0)
        if form and b.spell_in_flight_kind(cat.index(name), form) != "flies":
            form = 0 if form == 1 else form
        if b.spell_in_flight_kind(cat.index(name), form) != "flies":
            left.append(name)
            continue
        x, y = to_sim(u["x"], u["y"])
        ax, ay = to_sim(u["aim_x"], u["aim_y"])
        out.append((cat.index(name), form, sim_team(u["team"]), x, y, ax, ay, u.get("level") or -1, 0))
    return out, left


def rolling_spells(state, cat, b):
    out = []
    for u in state["units"]:
        if u["kind"] != "projectile" or u.get("card", 0) // 1000000 != 28:
            continue
        name = (u.get("name") or "").replace("_EV1", "").replace("_hero", "")
        if name not in cat or b.spell_in_flight_kind(cat.index(name), 0) != "rolls":
            continue
        x, y = to_sim(u["x"], u["y"])
        ax, ay = to_sim(u["aim_x"], u["aim_y"]) if u.get("aim_x") is not None else (None, None)
        out.append((name, sim_team(u["team"]), x, y, ax, ay, u.get("level") or 0,
                    (u.get("unit") or "").endswith("Rolling")))
    return out


def deck_ids(cat, names, pad=("Knight", "Archer", "Giant", "Musketeer", "MiniPekka", "Minions", "Fireball", "Arrows")):
    out = [cat.index(n) for n in names if n in cat]
    for n in pad:
        if len(out) >= 8:
            break
        if cat.index(n) not in out:
            out.append(cat.index(n))
    return out[:8]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dump")
    ap.add_argument("battle_ms", type=int)
    ap.add_argument("--seconds", type=float, default=5.0)
    a = ap.parse_args()

    cards = json.loads((Path(__file__).resolve().parent.parent / "gamedata" / "cards.json").read_text())
    states = load_states(a.dump)
    s0 = nearest(states, a.battle_ms)
    s1 = nearest(states, s0["battle_ms"] + int(a.seconds * 1000))
    ticks = (s1["battle_ms"] - s0["battle_ms"]) // 50
    b, cat, tower_hp, tower_lv, king_lv, spawns, notes = build(s0)

    def names(team):
        out = []
        for c in s0["players"][team].get("cards_seen", []):
            n = cards.get(str(c), {}).get("name", "")
            out.append(n.replace("_EV1", "").replace("_hero", ""))
        return out
    decks = [deck_ids(cat, names("1")), deck_ids(cat, names("0"))]
    elixir = [int(s0["players"]["1"]["elixir"] * 1000), int(s0["players"]["0"]["elixir"] * 1000)]
    b.reset(0, decks, 0, s0["battle_ms"] // 50, elixir, tower_hp, [],
            tower_levels=tower_lv, king_levels=king_lv, unit_spawns=spawns)
    print(f"loaded battle_ms {s0['battle_ms']}: {len(spawns)} units, towers {tower_hp}, elixir {elixir}")
    for n in notes:
        print("  note:", n)
    b.step([], ticks)
    out = json.loads(b.state_json())
    F = royalesim.ENTITY_FIELDS
    ents = [dict(zip(F, e)) for e in out["entities"]] if isinstance(out, dict) and "entities" in out else None
    if ents is None:
        print("state_json keys:", list(out) if isinstance(out, dict) else type(out))
        return
    print(f"\nafter {ticks} ticks ({ticks / 20:.1f} s) with nobody playing a card - simulator vs the real match at {s1['battle_ms']} ms")
    real_t = {(u["team"], u["kind"], u["x"] < 9000): u for u in s1["units"] if "tower" in u["kind"]}
    print("towers (dump team, tower): simulated hp / real hp")
    for e in ents:
        if e["kind"] in (2, 3):
            x, y = from_sim(e["x"], e["y"])
            kind = "king_tower" if e["kind"] == 2 else "princess_tower"
            r = real_t.get((sim_team(e["team"]), kind, x < 9000))
            print(f"  team {sim_team(e['team'])} {kind:14} x={x:6.0f}: {e['hp']:5} / {r['hp'] if r else 'gone'}")
    print("troops: simulated (x, y, hp)   nearest real unit of the same card and team (x, y, hp)   distance in tiles")
    real_units = [u for u in s1["units"] if u["kind"] == "unit"]
    for e in ents:
        if e["kind"] in (0, 1):
            x, y = from_sim(e["x"], e["y"])
            nm = cat[e["card_id"]] if 0 <= e["card_id"] < len(cat) else str(e.get("unit_type"))
            same = [u for u in real_units if u["team"] == sim_team(e["team"])]
            if same:
                r = min(same, key=lambda u: (u["x"] - x) ** 2 + (u["y"] - y) ** 2)
                d = ((r["x"] - x) ** 2 + (r["y"] - y) ** 2) ** 0.5 / 1000
                print(f"  team {sim_team(e['team'])} {nm:12} ({x:6.0f},{y:6.0f},{e['hp']:5})   {r['name']:12} ({r['x']:6},{r['y']:6},{r['hp']})   {d:.2f}")
            else:
                print(f"  team {sim_team(e['team'])} {nm:12} ({x:6.0f},{y:6.0f},{e['hp']:5})   no real unit of that team left")
    print(f"real match then has {len(real_units)} troops; simulator has {sum(1 for e in ents if e['kind'] in (0, 1))}")


if __name__ == "__main__":
    main()
