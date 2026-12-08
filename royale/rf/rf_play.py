import json
import math
import os
import random
import sys
import time
from pathlib import Path

import numpy as np
import royalesim
import torch
import torch.nn.functional as F

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from royalefish12m import load_model

SUB = royalesim.SUBTILE_PER_MILLITILE
EF = {n: i for i, n in enumerate(royalesim.ENTITY_FIELDS)}
BITS = {n: 1 << i for i, n in enumerate(royalesim.STATUS_BITS)}
TABLE = "client160635007_20261103"
TABLE_OV = {"cards.CARD_TABLE": json.dumps(TABLE),
            "placement.SPELL_AS_DEPLOY_NO_DEPLOY_CELLS": json.dumps("client16635_can_place_on_buildings")}
OLD_TABLE = os.environ.get("RF_OLD_TABLE") == "1"
if OLD_TABLE:
    TABLE_OV = None
LAND = 20
DECISION_TICKS = 10
ABILITY_SLOT = 4
MAXE, ENT_W = 64, 20
T, WAIT_LOG = 0.5, math.log(4.0)

_plain = royalesim.Battle(card_names=None, slot_of_k=[[0, 1, 2]] * 2)
CATALOGUE = {r[0]: r for r in json.loads(_plain.catalogue_json())}
VOCAB = ["<pad>", "<king>", "<princess>", "<unknown>"] + list(CATALOGUE)
VID = {n: i for i, n in enumerate(VOCAB)}
_units = json.loads(_plain.unit_types_json())
_new = json.loads(royalesim.Battle(card_names=None, slot_of_k=[[0, 1, 2]] * 2,
                                   calibration_overrides={"cards.CARD_TABLE": json.dumps(TABLE)}).unit_types_json())
_all = _units + [u for u in _new if u not in _units]
UNIT_REMAP = [_all.index(u) for u in _new]
if OLD_TABLE:
    UNIT_REMAP = list(range(len(_units)))
assert VOCAB == json.loads((HERE / "royalefish12m" / "meta.json").read_text())["vocab"], "card list differs"


class Game:

    def __init__(self, seed, deck0, forms0, deck1, forms1, level=16):
        rng = random.Random(seed)
        self.decks, self.forms = [], []
        for d, f in ((deck0, forms0), (deck1, forms1)):
            order = list(range(8))
            rng.shuffle(order)
            self.decks.append([d[i] for i in order])
            self.forms.append([f[i] for i in order])
        self.names = list(dict.fromkeys(self.decks[0] + self.decks[1]))
        self.b = royalesim.Battle(card_names=self.names, slot_of_k=[[0, 1, 2]] * 2, calibration_overrides=TABLE_OV)
        self.b.reset(seed, [[self.names.index(c) for c in d] for d in self.decks], 0, 0, [6000, 6000], None, [],
                     forms=self.forms, levels=[[level] * 8, [level] * 8], tower_levels=[level, level])
        self.b.set_command_delay_ticks(LAND, LAND)
        self.history = []
        self.plays = [0, 0]
        self.refused = [0, 0]
        self.done, self.winner = False, -1
        self.state = json.loads(self.b.state_json())

    def hand_form(self, team, name):
        d = self.decks[team]
        f = self.forms[team][d.index(name)] if name in d else 0
        if f != 1:
            return f
        for r in self.state["players"][team]["evo"]:
            if 0 <= r[0] < len(self.names) and self.names[r[0]] == name:
                return 1 if r[2] else 0
        return 0

    def can_play(self, team):
        p = self.state["players"][team]
        if p["pending"]:
            return False
        ready = any(r[0] and r[2] * 1000 <= p["elixir_milli"] for r in p["abilities"])
        return ready or any(c <= p["elixir_milli"] // 1000 for c in p["hand_costs"])

    def step(self, actions):
        cmds, meta = [], []
        for team, (slot, cx, cy) in actions.items():
            if slot >= ABILITY_SLOT:
                rows = self.state["players"][team]["abilities"]
                want = slot - ABILITY_SLOT
                btn = want if want < len(rows) and rows[want][0] else next((k for k, r in enumerate(rows) if r[0]), 0)
                cmds.append((team, ABILITY_SLOT + btn, 0, 0))
                meta.append((team, None, None))
                continue
            if team == 1:
                cx, cy = 17 - cx, 31 - cy
            x, y = cx * 1000 + 500, cy * 1000 + 500
            name = self.names[self.state["players"][team]["hand"][slot]]
            cmds.append((team, slot, x * SUB, y * SUB))
            meta.append((team, name, self.hand_form(team, name)))
        res = self.b.step(cmds, 1) if cmds else self.b.step([], 1)
        for (team, name, form), (_, _slot, x, y), r in zip(meta, cmds, res or []):
            if r[1] != 0:
                self.refused[team] += 1
            elif name is not None:
                self.history.append((self.state["tick"], team, name, form, x / SUB, y / SUB))
                self.plays[team] += 1
        self.b.step([], DECISION_TICKS - 1)
        self.state = json.loads(self.b.state_json())
        if self.state["game_over"] or self.state["tick"] >= 7200:
            self.done, self.winner = True, self.state["winner"]


def encode(g, team):
    st, names = g.state, g.names

    def vid(i):
        return VID.get(names[i], VID["<unknown>"]) if 0 <= i < len(names) else VID["<unknown>"]

    rows = []
    for e in st["entities"]:
        x, y, tm = e[EF["x"]] // SUB, e[EF["y"]] // SUB, e[EF["team"]]
        if team == 1:
            x, y, tm = 18000 - x, 32000 - y, 1 - tm
        kind, hp, mhp, fl, ut = e[EF["kind"]], e[EF["hp"]], e[EF["max_hp"]], e[EF["status_flags"]] or 0, e[EF["unit_type"]]
        nid = VID["<king>"] if kind == 2 else VID["<princess>"] if kind == 3 else vid(e[EF["card_id"]])
        form = 2 if fl & BITS["hero"] else 1 if fl & BITS["evolved"] else 0
        dep, stun, kb, ph = e[EF["deploy_ticks"]], e[EF["stun_ticks"]], e[EF["knockback_ticks"]], e[EF["attack_phase"]]
        rows.append([nid, (UNIT_REMAP[ut] + 1) if ut is not None and ut >= 0 else 0, form, 1.0 if tm == 0 else 0.0,
                     x / 18000, y / 32000, hp / max(1, mhp), math.log1p(max(mhp, 0)) / 9,
                     1.0 if e[EF["flying"]] else 0.0, 1.0 if dep and dep > 0 else 0.0, 1.0 if ph and ph > 0 else 0.0,
                     1.0 if kind in (2, 3) else 0.0, 1.0 if stun and stun > 0 else 0.0, 1.0 if kb and kb > 0 else 0.0,
                     1.0 if (e[EF["shield"]] or 0) > 0 else 0.0, 1.0 if (e[EF["charge"]] or 0) else 0.0,
                     min(len(e[EF["buffs"]] or ()), 4) / 4, 1.0 if fl & BITS["ability_windup"] else 0.0,
                     1.0 if fl & BITS["ability_active"] else 0.0, 0.0])
    for s in st["spells"]:
        ax, ay, tm = s[5] // SUB, s[6] // SUB, s[0]
        if team == 1:
            ax, ay, tm = 18000 - ax, 32000 - ay, 1 - tm
        rows.append([vid(s[1]), 0, 0, 1.0 if tm == 0 else 0.0, ax / 18000, ay / 32000, 1.0, 0.0, 0, 1.0, 0, 0, 0, 0, 0, 0,
                     min(max(s[7], 0), 60) / 60, 0, 0, 1.0])
    rows.sort(key=lambda r: (r[11] == 0.0, r[19], abs(r[5] * 32000 - 16000)))
    E = np.array(rows[:MAXE], np.float32).reshape(-1, ENT_W)

    me, op = st["players"][team], st["players"][1 - team]
    now = st["tick"] + LAND
    th = list(me["tower_hp"]) + list(op["tower_hp"])
    maxk, maxp = max(th[0], th[3], 1), max(th[1], th[2], th[4], th[5], 1)
    G = [me["elixir_milli"] / 10000, now / 7200, 1.0 if st["overtime"] else 0.0, th[0] / maxk, th[1] / maxp, th[2] / maxp,
         th[3] / maxk, th[4] / maxp, th[5] / maxp, (st.get("elixir_rate") or 1) / 3]
    buttons, ready = [[0, 0]] * 3, 0
    for k in range(3):
        r = me["abilities"][k] if k < len(me["abilities"]) else None
        ok = bool(r and r[0] and r[2] * 1000 <= me["elixir_milli"])
        ready |= (1 << k) if ok else 0
        G += [1.0 if ok else 0.0, 1.0 if r and r[1] else 0.0, (r[2] / 10) if r else 0.0]
        if r:
            buttons[k] = [vid(r[3]), 2]
    for k in range(3):
        r = op["abilities"][k] if k < len(op["abilities"]) else None
        G += [1.0 if r and r[0] else 0.0, 1.0 if r and r[1] else 0.0]

    evo = {r[0]: r for r in me["evo"]}
    deck_form = dict(zip(g.decks[team], g.forms[team]))
    H = np.zeros((8, 3), np.int64)
    for k, c in enumerate(list(me["hand"])[:4] + [me["next_card"]]):
        if c is None or c < 0:
            continue
        r = evo.get(c)
        form = (1 if r[2] else 0) if r else (2 if deck_form.get(names[c]) == 2 else 0)
        H[k] = [vid(c), form, int(100 * min(r[1] / max(r[3], 1), 1)) if r else 0]
    for k, b in enumerate(buttons):
        H[5 + k] = [b[0], b[1], 0]

    mem = []
    for (tk, tm, nm, f, x, y) in g.history[-160:]:
        land, mine = tk + LAND, tm == team
        if not mine and land > now - LAND:
            continue
        mx, my = (18000 - x, 32000 - y) if team == 1 else (x, y)
        mem.append((VID.get(nm, 3), f, 1.0 if mine else 0.0, mx / 18000, my / 32000, (now - land) / 600, 1.0))
    M = np.array(mem, np.float32).reshape(-1, 7)

    hand, cost = list(me["hand"])[:4], me["hand_costs"]
    A = [k < len(cost) and cost[k] * 1000 <= me["elixir_milli"] for k in range(4)]
    S = [k < len(hand) and CATALOGUE[names[hand[k]]][1] in (2, 4, 5) for k in range(4)]
    forced = any(A) and me["elixir_milli"] >= 10000 and not any(h[1] == team for h in g.history)
    return E, np.array(G, np.float32), H, M, ready, A, S, forced


class Fish:

    def __init__(self, path, seed=0, device=None):
        self.dev = torch.device(device or ("cuda" if torch.cuda.is_available() else "cpu"))
        self.net, self.tau = load_model(str(path), device=self.dev)
        self.gen = torch.Generator(device="cpu").manual_seed(seed)
        self.own = torch.zeros(576, dtype=torch.bool)
        self.own[:15 * 18] = True
        self.asked = self.waited = 0

    @torch.no_grad()
    def choose(self, g, team, allowed=None):
        E, G, H, M, ready, A, S, forced = encode(g, team)
        for k, cells in (allowed or {}).items():
            if 0 <= int(k) < 4 and not cells:
                A[int(k)] = False
        forced = forced and any(A)
        f = lambda a, ty: torch.as_tensor(a, device=self.dev).to(ty)[None]
        if len(E) == 0:
            E = np.zeros((1, ENT_W), np.float32)
        if len(M) == 0:
            M = np.zeros((1, 7), np.float32)
        n = torch.tensor([min(len(E), MAXE)], device=self.dev)
        h, lg = self.net(f(E, torch.float32), n, f(G, torch.float32), f(H, torch.long), f(M, torch.float32),
                         torch.tensor([ready], device=self.dev))
        lg = lg.float().cpu()[0].clone()
        lg[1:5] = lg[1:5].masked_fill(~torch.tensor(A), -1e4)
        act = lg[1:]
        z = torch.logsumexp(act, -1) - (lg[0] + WAIT_LOG)
        x = (z - math.log(self.tau / (1 - self.tau))) / T
        lp = torch.cat([F.logsigmoid(-x)[None], F.logsigmoid(x) + F.log_softmax(act / T, -1)])
        if forced:
            lp[0] = -1e4
            lp[5:] = -1e4
        c = int(torch.multinomial(torch.softmax(lp, -1), 1, generator=self.gen)) - 1
        self.asked += 1
        if c < 0:
            self.waited += 1
            return None
        if c >= 4:
            return (c, 0, 0)
        mask = self.own.clone()
        if S[c]:
            mask[:] = True
        cells = (allowed or {}).get(c, (allowed or {}).get(str(c)))
        if cells:
            only = torch.zeros(576, dtype=torch.bool)
            only[torch.tensor([int(x) for x in cells if 0 <= int(x) < 576], dtype=torch.long)] = True
            mask &= only
        cl = (self.net.pos_logits(h, torch.tensor([c], device=self.dev)).float().cpu()[0] / T).masked_fill(~mask, -1e9)
        cell = int(torch.multinomial(torch.softmax(cl, -1), 1, generator=self.gen))
        return (c, cell % 18, cell // 18)


def main():
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("games", nargs="?", type=int, default=4)
    ap.add_argument("seed", nargs="?", type=int, default=0)
    ap.add_argument("--model", default=str(HERE / "models" / "B-general-12m-424k.pt"))
    ap.add_argument("--deck", type=int, default=-1, help="one deck of decks.json for both sides (default: drawn by weight)")
    a = ap.parse_args()
    decks = json.loads((HERE / "decks.json").read_text())
    rng = random.Random(a.seed)
    fish = [Fish(a.model, a.seed + 1), Fish(a.model, a.seed + 2)]
    wins, t0 = [0, 0, 0], time.time()
    for n in range(a.games):
        d0 = decks[a.deck] if a.deck >= 0 else rng.choices(decks, [d["w"] for d in decks])[0]
        d1 = decks[a.deck] if a.deck >= 0 else rng.choices(decks, [d["w"] for d in decks])[0]
        g = Game(a.seed + n, d0["d"], d0["f"], d1["d"], d1["f"])
        while not g.done:
            acts = {}
            for team in (0, 1):
                if g.can_play(team):
                    move = fish[team].choose(g, team)
                    if move is not None:
                        acts[team] = move
            g.step(acts)
        hp = [sum(max(0, v) for v in p["tower_hp"]) for p in g.state["players"]]
        crowns = [p["crowns"] for p in g.state["players"]]
        wins[g.winner if g.winner in (0, 1) else 2] += 1
        print(f"game {n + 1}: winner {g.winner}, crowns {crowns}, tower hp {hp}, {g.state['tick'] / 20:.0f} s, "
              f"cards played {g.plays}, refused {g.refused}", flush=True)
    print(f"side 0 won {wins[0]}, side 1 won {wins[1]}, draws {wins[2]}; {(time.time() - t0) / 60:.1f} min on {fish[0].dev}; "
          f"it waited at {sum(f.waited for f in fish)} of {sum(f.asked for f in fish)} decisions")


if __name__ == "__main__":
    main()
