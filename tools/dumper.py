import argparse
import os
import json
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths
import crscan
import replayctl

VT_MANAGER = 0x1CACD38
VT_UNIT = 0x1CAC170
VT_KING = 0x1CACE08
VT_HITPOINTS = 0x1CB31F8
VT_AREA = 0x1CABF58
VT_PROJECTILE = 0x1CAC908
VT_HAND = 0x1BF2648
VT_DECK, VT_SPELL = 0x1CB38C0, 0x1CB48D0
DECK_HOLDER, DECK_BLUE = 0xA8, 0x90
DECK_OF_TEAM = {1: 0x90, 0: 0x88}
RARITY_FLOOR = {"Common": 1, "Rare": 3, "Epic": 6, "Legendary": 9, "Champion": 11}
HAND_FLAG, HAND_SLOTS, HAND_NEXT = 0x200, 0x118, 0x178
ARENA_W, ARENA_H = 18000, 32000
TAG = os.getpid()
MAX_UNITS = 1024


class Conn:

    def __init__(self):
        self.s = socket.create_connection(("127.0.0.1", crscan.PORT), timeout=5)
        self.s.settimeout(120)
        self.f = self.s.makefile("rb")

    def close(self):
        try:
            self.s.close()
        except OSError:
            pass

    def _reply(self):
        header = self.f.readline()
        if not header:
            raise ConnectionError("helper closed the connection")
        tag, _, n = header.decode().strip().partition(" ")
        payload = self.f.read(int(n))
        return payload if tag == "OK" else None

    def text(self, line):
        self.s.sendall(line.encode() + b"\n")
        r = self._reply()
        if r is None:
            raise RuntimeError(f"helper refused: {line}")
        return r.decode(errors="replace")

    def reads(self, wants):
        if not wants:
            return []
        self.s.sendall("".join(f"read {a:x} {n}\n" for a, n in wants).encode())
        out = []
        for _, n in wants:
            r = self._reply()
            out.append(r if r is not None and len(r) == n else None)
        return out

    def read(self, addr, n):
        return self.reads([(addr, n)])[0]


def u64(b, o):
    return struct.unpack_from("<Q", b, o)[0]


def i32(b, o):
    return struct.unpack_from("<i", b, o)[0]


class Battle:
    def __init__(self, conn, cards):
        self.c = conn
        self.cards = cards
        rows = conn.text("maps all,path:libg.so").splitlines()
        self.base = min(int(r.split(" ")[0], 16) for r in rows)
        self.mgr = None
        self.def_names = {}
        self.hand = None
        self.hand_tried = 0.0
        self.card_of_def = {}
        self.deck, self.deck_mgr, self.deck_tried = None, None, 0.0

    def read_deck(self, hand=None):
        if self.deck_mgr == self.mgr and (self.deck or time.monotonic() - self.deck_tried < 2):
            return self.deck
        self.deck, self.side, self.deck_mgr, self.deck_tried = None, None, self.mgr, time.monotonic()
        def base(n):
            return n[:-4] if n.endswith("_EV1") else n[:-5] if n.endswith("_hero") else n
        mine = {base(c) for c in (hand or []) if c}
        if len(mine) < 4:
            return None
        for team in (1, 0):
            deck = self._deck_at(DECK_OF_TEAM[team])
            if deck and mine <= {x["card"] for x in deck}:
                self.deck, self.side = deck, team
                return deck
        return None

    def _deck_at(self, off):
        h = self.c.read(self.mgr + DECK_HOLDER, 8)
        if not h or not self.plausible_ptr(u64(h, 0)):
            return None
        d = self.c.read(u64(h, 0) + off, 8)
        if not d or not self.plausible_ptr(u64(d, 0)):
            return None
        deck = self.c.read(u64(d, 0), 0x30)
        if not deck or u64(deck, 0) != self.base + VT_DECK or i32(deck, 0x28) != 8:
            return None
        arr = self.c.read(u64(deck, 0x20), 64)
        if not arr:
            return None
        spells = self.c.reads([(q, 0x20) for q in struct.unpack("<8Q", arr)])
        if any(sp is None or u64(sp, 0) != self.base + VT_SPELL for sp in spells):
            return None
        ids = self.c.reads([(u64(sp, 0x10) + 0x44, 4) for sp in spells])
        out = []
        for sp, b in zip(spells, ids):
            c = self.cards.get(str(i32(b, 0))) if b else None
            if not c:
                return None
            name = c["name"]
            for suffix in ("_EV1", "_hero"):
                if name.endswith(suffix):
                    name = name[: -len(suffix)]
            out.append({"card": name, "level": i32(sp, 0x18) + RARITY_FLOOR.get(c.get("rarity"), 1)})
        return out

    def locate_hand(self):
        self.hand_tried = time.monotonic()
        self.c.text(f"scan _hand{TAG} new ptr regions=rw eq 0x{self.base + VT_HAND:x}")
        rows = self.c.text(f"list _hand{TAG} 0 50").splitlines()
        self.c.text(f"drop _hand{TAG}")
        found = []
        for r in rows:
            if r and r[0] in "0123456789abcdef":
                addr = int(r.split(" ")[0], 16)
                flag = self.c.read(addr + HAND_FLAG, 4)
                if flag is not None and i32(flag, 0) == 0:
                    found.append(addr)
        if len(found) == 1:
            self.hand = found[0]
            return self.hand
        valid = []
        for addr in found:
            slots = self.c.read(addr + HAND_SLOTS, 32)
            if not slots:
                continue
            defs = struct.unpack("<4Q", slots)
            if not all(self.plausible_ptr(d) for d in defs):
                continue
            ids = self.c.reads([(d + 0x44, 4) for d in defs])
            if all(b and str(i32(b, 0)) in self.cards for b in ids):
                valid.append(addr)
        self.hand = valid[-1] if len(valid) == 1 else None
        return self.hand

    def read_hand(self):
        if self.hand is None:
            if time.monotonic() - self.hand_tried < 3 or not self.locate_hand():
                return None
        h = self.c.read(self.hand, 0x180)
        if h is None or u64(h, 0) != self.base + VT_HAND or i32(self.c.read(self.hand + HAND_FLAG, 4) or bytes(4), 0) != 0:
            self.hand = None
            return None
        defs = list(struct.unpack_from("<4Q", h, HAND_SLOTS))
        nxt = 0
        holder = u64(h, HAND_NEXT)
        if self.plausible_ptr(holder):
            sp = self.c.read(holder + 0xB0, 8)
            if sp and self.plausible_ptr(u64(sp, 0)):
                d = self.c.read(u64(sp, 0) + 0xB8, 8)
                nxt = u64(d, 0) if d else 0
        defs.append(nxt)
        todo = [d for d in defs if self.plausible_ptr(d) and d not in self.card_of_def]
        for d, b in zip(todo, self.c.reads([(d + 0x44, 4) for d in todo])):
            c = self.cards.get(str(i32(b, 0))) if b else None
            name = c["name"] if c else None
            for suffix in ("_EV1", "_hero"):
                if name and name.endswith(suffix):
                    name = name[: -len(suffix)]
            if name:
                self.card_of_def[d] = name
        names = [self.card_of_def.get(d) for d in defs]
        if None in names[:4]:
            return None
        return names[:4], names[4]

    def plausible_ptr(self, p):
        return p and p % 8 == 0 and 0x10000 < p < 0x800000000000

    def locate(self):
        self.c.text(f"scan _dump{TAG} new ptr regions=rw eq 0x{self.base + VT_MANAGER:x}")
        rows = self.c.text(f"list _dump{TAG} 0 2000").splitlines()
        self.c.text(f"drop _dump{TAG}")
        best = None
        for r in rows:
            if not r or r[0] not in "0123456789abcdef":
                continue
            addr = int(r.split(" ")[0], 16)
            b = self.c.read(addr, 0x18)
            if b is None:
                continue
            arr, cap, cnt = u64(b, 8), i32(b, 0x10), i32(b, 0x14)
            if self.plausible_ptr(arr) and 0 < cnt <= cap <= MAX_UNITS and (best is None or cnt > best[1]):
                best = (addr, cnt)
        new_mgr = best[0] if best else None
        if new_mgr != self.mgr:
            self.hand, self.hand_tried = None, 0.0
            self.deck, self.deck_mgr, self.deck_tried = None, None, 0.0
        self.mgr = new_mgr
        return self.mgr

    def read_once(self):
        m = self.c.read(self.mgr, 0x18)
        if m is None or u64(m, 0) != self.base + VT_MANAGER:
            return None, "manager vtable no longer there"
        arr, cap, cnt = u64(m, 8), i32(m, 0x10), i32(m, 0x14)
        if not (self.plausible_ptr(arr) and 0 <= cnt <= cap <= MAX_UNITS):
            return None, f"manager list looks wrong (count {cnt}, capacity {cap})"
        if cnt == 0:
            return {"battle_ms": None, "players": {}, "units": []}, []
        a = self.c.read(arr, 8 * cnt)
        if a is None:
            return None, "unit array unreadable"
        ptrs = struct.unpack(f"<{cnt}Q", a)
        objs = self.c.reads([(p, 0x410) for p in ptrs])
        defs = [u64(o, 0x48) if o else 0 for o in objs]
        todo = sorted({d for d in defs if self.plausible_ptr(d) and d not in self.def_names})
        if todo:
            heads = self.c.reads([(d, 0x38) for d in todo])
            ptrs_n = [u64(h, 0x30) if h else 0 for h in heads]
            texts = self.c.reads([(q, 48) if self.plausible_ptr(q) else (0, 0) for q in ptrs_n])
            for d, t, h in zip(todo, texts, heads):
                name = t.split(bytes(1), 1)[0].decode("ascii", "replace") if t else ""
                if h and 0 < i32(h, 0x28) < 8:
                    name = h[0x30:0x30 + i32(h, 0x28)].decode("ascii", "replace")
                self.def_names[d] = name if name.isidentifier() else None
        comp_arrays = self.c.reads([(u64(o, 0x18), 0x40) if o and self.plausible_ptr(u64(o, 0x18)) else (0, 0)
                                    for o in objs])
        want = []
        for ca in comp_arrays:
            p = u64(ca, 0x10) if ca else 0
            want.append((p, 0x18) if self.plausible_ptr(p) else (0, 0))
        comps = self.c.reads(want)
        hand = self.read_hand()
        m2 = self.c.read(self.mgr, 0x18)
        if m2 != m:
            return "torn", "list changed while reading"

        problems, units, players, battle_ms = [], [], {}, None
        for p, o, hc, d in zip(ptrs, objs, comps, defs):
            if o is None:
                problems.append(f"object {p:x} unreadable")
                continue
            vt = u64(o, 0) - self.base
            u = {"id": i32(o, 0x08), "team": i32(o, 0x9C), "x": i32(o, 0xA0), "y": i32(o, 0xA4),
                 "card": i32(o, 0xD0), "level": i32(o, 0x148) + 1, "age_ms": i32(o, 0x150), "addr": f"{p:x}"}
            if vt == VT_KING:
                u["kind"] = "king_tower"
            elif vt == VT_UNIT:
                u["kind"] = "princess_tower" if u["card"] == -1 else "unit"
            elif vt == VT_PROJECTILE:
                u["kind"] = "projectile"
            elif vt == VT_AREA:
                u["kind"] = "area_effect"
            else:
                u["kind"] = "other"
                u["vtable"] = f"libg+0x{vt:x}" if 0 <= vt < 0x4000000 else "?"
            u["name"] = self.cards.get(str(u["card"]), {}).get("name") if u["card"] > 0 else u["kind"]
            if u["kind"] not in ("unit", "princess_tower", "king_tower"):
                off = {"projectile": 0x1C0, "area_effect": 0x124}.get(u["kind"])
                v = i32(o, off) if off else -1
                u["level"] = v + 1 if 1 <= v <= 19 else None
                if u["kind"] == "projectile":
                    ax, ay = i32(o, 0x148), i32(o, 0x14C)
                    if 0 <= ax <= 18000 and 0 <= ay <= 32000:
                        u["aim_x"], u["aim_y"] = ax, ay
            elif not 1 <= u["level"] <= 20:
                problems.append(f"id {u['id']}: level {u['level']}")
            u["unit"] = self.def_names.get(d)
            un = u["unit"] or ""
            if u["kind"] == "unit" and (un.endswith("Dig") or (un in ("Miner", "MightyMiner") and u["age_ms"] < 3000)
                                        or (un.startswith("GoblinDrill") and u["age_ms"] == 0)):
                self._dig_log(u, o)
                if DIG_TARGET and (un.endswith("Dig") or (un == "Miner" and u["age_ms"] == 0)):
                    kept = self.__dict__.setdefault("_dig_kept", {})
                    spot = self._dig_target(o)
                    if spot:
                        kept[u["id"]] = (spot, time.monotonic())
                    elif u["id"] in kept and time.monotonic() - kept[u["id"]][1] < 6:
                        spot = kept[u["id"]][0]
                    if spot:
                        u["dig_x"], u["dig_y"] = spot
            u["evolved"] = u["card"] // 1000000 == 13
            u["hero"] = u["card"] // 1000000 == 203
            if u["name"] and u["name"].endswith("_EV1"):
                u["name"] = u["name"][:-4]
            if u["name"] and u["name"].endswith("_hero"):
                u["name"] = u["name"][:-5]
            if hc and u64(hc, 0) == self.base + VT_HITPOINTS and u64(hc, 8) == p:
                u["hp"], u["max_hp"] = i32(hc, 0x10), i32(hc, 0x14)
            else:
                u["hp"] = u["max_hp"] = None

            tag = f"id {u['id']}"
            if u["kind"] in ("unit", "princess_tower", "king_tower"):
                if u64(o, 0x10) != self.mgr:
                    problems.append(f"{tag}: does not point back at the manager")
                if u["team"] not in (0, 1):
                    problems.append(f"{tag}: team {u['team']}")
                if not (0 <= u["x"] <= ARENA_W and -2000 <= u["y"] <= ARENA_H + 2000):
                    problems.append(f"{tag}: position ({u['x']},{u['y']}) outside the arena")
                if not 5000000 <= u["id"] < 6000000:
                    problems.append(f"{tag}: instance id out of range")
                if u["hp"] is not None and not (0 <= u["hp"] <= 200000 and 0 <= u["max_hp"] <= 200000
                                                and u["hp"] <= 3 * max(u["max_hp"], 1)):
                    problems.append(f"{tag}: hp {u['hp']}/{u['max_hp']}")
                if u["kind"] == "unit" and u["name"] is None:
                    problems.append(f"{tag}: unknown card id {u['card']}")
            if vt == VT_KING:
                battle_ms = u["age_ms"]
                e = i32(o, 0x360)
                players[str(u["team"])] = {
                    "elixir": e / 10000, "elixir_spent": i32(o, 0x3B0) / 10000,
                    "cards_played": i32(o, 0x388),
                    "cards_seen": [c for c in struct.unpack_from("<8i", o, 0x2E0) if c != -1]}
                if not 0 <= e <= 100000:
                    problems.append(f"team {u['team']}: elixir {e / 10000}")
            units.append(u)
        deck = self.read_deck(hand[0]) if hand else None
        local = self._local_team(players, hand, deck, battle_ms, getattr(self, "side", None) if deck else None)
        if local == 0 and len(players) == 2:
            for u in units:
                if u.get("team") in (0, 1):
                    u["team"] = 1 - u["team"]
                if isinstance(u.get("x"), int) and isinstance(u.get("y"), int):
                    u["x"], u["y"] = ARENA_W - u["x"], ARENA_H - u["y"]
                if u.get("aim_x") is not None:
                    u["aim_x"], u["aim_y"] = ARENA_W - u["aim_x"], ARENA_H - u["aim_y"]
                if u.get("dig_x") is not None:
                    u["dig_x"], u["dig_y"] = ARENA_W - u["dig_x"], ARENA_H - u["dig_y"]
            players = {"0": players["1"], "1": players["0"]}
        if hand and "1" in players:
            players["1"]["hand"], players["1"]["next"] = hand
            if deck:
                players["1"]["deck"] = deck
        ids = [u["id"] for u in units if u["kind"] in ("unit", "princess_tower", "king_tower")]
        if len(set(ids)) != len(ids):
            problems.append("duplicate instance ids")
        if units and len(players) != 2:
            problems.append(f"{len(players)} king towers in the list (expected 2)")
        rec = {"battle_ms": battle_ms, "players": players, "units": units, "local_team": local}
        return rec, problems

    def _dig_target(self, o):
        try:
            p1 = u64(o, 0x18)
            if not 0x10000000000 <= p1 < 0x800000000000:
                return None
            p2 = u64(self.c.read(p1 + 8, 8), 0)
            if not 0x10000000000 <= p2 < 0x800000000000:
                return None
            xy = self.c.read(p2 + 0x1AC, 8)
            x, y = i32(xy, 0), i32(xy, 4)
            return [x, y] if 0 < x < 18000 and 0 < y < 32000 else None
        except Exception:
            return None

    def _dig_log(self, u, o):
        try:
            seen = self.__dict__.setdefault("_dig_seen", {})
            now = time.monotonic()
            if now - seen.get(u["id"], 0) < 0.15:
                return
            seen[u["id"]] = now
            if not paths.DEBUG:
                return
            d = paths.LOGS
            d.mkdir(exist_ok=True)
            with open(d / "dig_raw.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps({"wall": time.time(), "id": u["id"], "unit": u["unit"], "team": u["team"],
                                    "x": u["x"], "y": u["y"], "age_ms": u["age_ms"], "raw": bytes(o).hex(),
                                    "dig": self._dig_target(o)}) + chr(10))
        except Exception:
            pass

    def _local_team(self, players, hand, deck, battle_ms, side=None):
        last = getattr(self, "_local_ms", None)
        if battle_ms is None or last is None or battle_ms < last - 1000:
            self._local = None
            self._hand_seen = set()
        self._local_ms = battle_ms
        if side is not None and battle_ms is not None and len(players) == 2:
            self._local = side
            return side
        if getattr(self, "_local", None) is not None or not hand or len(players) != 2:
            return getattr(self, "_local", None)
        ours = {x["card"] for x in deck} if deck else None
        if ours is None:
            self._hand_seen = getattr(self, "_hand_seen", set())
            self._hand_seen |= set(c for c in hand[0] if c) | ({hand[1]} if hand[1] else set())
            ours = self._hand_seen
        def base(n):
            return n[:-4] if n.endswith("_EV1") else n[:-5] if n.endswith("_hero") else n
        ours = {base(c) for c in ours}
        seen = {t: {base(self.cards.get(str(c), {}).get("name") or "?") for c in players[t]["cards_seen"]} for t in ("0", "1")}
        as_1 = len(seen["0"] - ours - {"?"}) + len(seen["1"] & ours)
        as_0 = len(seen["1"] - ours - {"?"}) + len(seen["0"] & ours)
        if as_1 == as_0:
            return None
        local = 1 if as_1 > as_0 else 0
        if abs(as_1 - as_0) >= 2:
            self._local = local
        return local

    def read(self):
        for _ in range(4):
            st, info = self.read_once()
            if st != "torn":
                return st, info
        return {"battle_ms": None, "players": {}, "units": [], "torn": True}, ["could not get a consistent read in 4 tries"]


DIG_TARGET = False


class Out:
    def __init__(self, outdir):
        self.dir = outdir
        (outdir / "frames").mkdir(parents=True, exist_ok=True)
        self.f = open(outdir / "state.jsonl", "a", encoding="utf-8")
        self.lock = threading.Lock()
        self.t0 = time.monotonic()
        self.counts = {}

    def now(self):
        return round(time.monotonic() - self.t0, 4)

    def write(self, rec):
        with self.lock:
            self.counts[rec["type"]] = self.counts.get(rec["type"], 0) + 1
            self.f.write(json.dumps(rec, separators=(",", ":")) + "\n")
            self.f.flush()

    def event(self, what, **kw):
        self.write({"type": "event", "t": self.now(), "event": what, **kw})
        print(f"[{self.now():8.2f}] {what} {kw if kw else ''}", flush=True)


def game_version():
    r = subprocess.run([replayctl.ADB, "-s", replayctl.SERIAL, "shell",
                        "dumpsys package com.supercell.clashroyale | grep versionName"],
                       capture_output=True, text=True, timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return r.stdout.strip().replace("versionName=", "") or None


def acquire(battle, out, stop):
    while not stop.is_set():
        if battle.locate():
            out.event("anchor_found", manager=f"{battle.mgr:x}")
            return True
        time.sleep(2)
    return False


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("outdir", type=Path)
    ap.add_argument("--stepped", action="store_true")
    ap.add_argument("--frame-interval", type=float, default=1.0)
    ap.add_argument("--step-seconds", type=float, default=0.3, help="--stepped: playback between frames")
    ap.add_argument("--no-frames", action="store_true")
    ap.add_argument("--max-seconds", type=float, default=0)
    ap.add_argument("--idle-stop", type=float, default=12.0)
    a = ap.parse_args()

    cards_file = Path(__file__).resolve().parent.parent / "gamedata" / "cards.json"
    cards = json.loads(cards_file.read_text()) if cards_file.exists() else {}
    conn = Conn()
    battle = Battle(conn, cards)
    out = Out(a.outdir)
    stop = threading.Event()
    out.write({"type": "header", "wall_time": time.strftime("%Y-%m-%d %H:%M:%S"), "mode": "stepped" if a.stepped else "live",
               "game_version": game_version(), "target": conn.text("status").strip().splitlines()[0],
               "libg_base": f"{battle.base:x}",
               "vtables": {"manager": VT_MANAGER, "unit": VT_UNIT, "king": VT_KING, "hitpoints": VT_HITPOINTS},
               "arena": [ARENA_W, ARENA_H], "screen": [900, 1600],
               "note": "t = seconds since this dump started (host monotonic clock); battle_ms = game clock"})

    seq = 0
    last = {"seq": None, "battle_ms": None}
    ms_of = {}

    def emit_state(st, problems):
        nonlocal seq
        seq += 1
        rec = {"type": "state", "seq": seq, "t": out.now(), **st}
        if problems:
            rec["problems"] = problems
        out.write(rec)
        last["seq"], last["battle_ms"] = seq, st["battle_ms"]
        ms_of[seq] = st["battle_ms"]
        return seq

    frame_n = 0

    def save_frame(im, **kw):
        nonlocal frame_n
        frame_n += 1
        name = f"frames/f_{frame_n:05d}_{kw.get('battle_ms') or 0}.png"
        im.save(a.outdir / name, compress_level=1)
        out.write({"type": "frame", "n": frame_n, "file": name, **kw})

    def frame_thread():
        while not stop.is_set():
            t_req, s_before = out.now(), last["seq"]
            try:
                im = replayctl.screencap()
            except Exception as e:
                out.event("screenshot_failed", error=str(e))
                time.sleep(1)
                continue
            t_got, s_after = out.now(), last["seq"]
            if s_before is not None:
                save_frame(im, t_request=t_req, t_received=t_got, seq_before=s_before, seq_after=s_after,
                           battle_ms=ms_of.get(s_before), battle_ms_latest=ms_of.get(s_after), exact=False)
            stop.wait(max(0.0, a.frame_interval - (out.now() - t_req)))

    def clock_moving():
        def ms():
            st, _ = battle.read()
            return st and st["battle_ms"]
        a0 = ms()
        time.sleep(0.25)
        return ms() != a0

    def set_running(want):
        for attempt in range(4):
            if clock_moving() == want:
                return True
            if attempt == 0 and not want:
                replayctl.tap(replayctl.PLAY_BTN)
                time.sleep(0.3)
            else:
                replayctl.press(replayctl.PLAY_BTN)
        return clock_moving() == want

    started = time.monotonic()
    try:
        if not acquire(battle, out, stop):
            return
        if not a.stepped and not a.no_frames:
            threading.Thread(target=frame_thread, daemon=True).start()
        prev_ms, prev_sig, moved_at, problems_seen, stuck = None, None, time.monotonic(), 0, 0
        while True:
            if a.max_seconds and time.monotonic() - started > a.max_seconds:
                out.event("stopped", reason="max-seconds reached")
                break
            if a.stepped:
                if not set_running(False):
                    out.event("stopped", reason="could not pause the replay")
                    break
                replayctl.wait_hidden()
            st, info = battle.read()
            if st is None:
                out.event("anchor_lost", reason=info)
                if not acquire(battle, out, stop):
                    break
                prev_ms = None
                continue
            ms = st["battle_ms"]
            if info:
                problems_seen += 1
            if prev_ms is not None and ms is not None and ms < prev_ms:
                out.event("clock_went_back", was=prev_ms, now=ms)
            if a.stepped:
                im = replayctl.screencap()
                st2, _ = battle.read()
                same = st2 is not None and st2.get("units") == st.get("units") and st2.get("players") == st.get("players")
                s = emit_state(st, info)
                if not a.no_frames:
                    save_frame(im, t_received=out.now(), seq_before=s, seq_after=s, battle_ms=ms, exact=bool(same))
                if not same:
                    out.event("frame_not_exact", seq=s)
                stuck = stuck + 1 if ms == prev_ms else 0
                prev_ms = ms
                if stuck >= 3 or not set_running(True):
                    out.event("stopped", reason="battle clock no longer advances (replay ended?)")
                    break
                time.sleep(a.step_seconds)
            else:
                sig = (ms, len(st["units"]))
                if sig != prev_sig:
                    emit_state(st, info)
                    moved_at = time.monotonic()
                elif time.monotonic() - moved_at > a.idle_stop:
                    out.event("stopped", reason="battle clock not moving (paused, ended or left)")
                    break
                prev_sig, prev_ms = sig, ms
                time.sleep(0.005)
    except KeyboardInterrupt:
        out.event("stopped", reason="interrupted")
    finally:
        stop.set()
        time.sleep(0.1)
        conn.close()
        print("written:", dict(out.counts), "->", a.outdir)


if __name__ == "__main__":
    main()
