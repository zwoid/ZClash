import argparse
import json
from pathlib import Path

BLUE, RED = 1, 0
ROOT = Path(__file__).resolve().parent.parent


def base_name(name):
    for suffix in ("_EV1", "_hero"):
        if name and name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def load(dump):
    cards = json.loads((ROOT / "gamedata" / "cards.json").read_text())
    states = []
    with open(Path(dump) / "state.jsonl", encoding="utf-8") as f:
        for line in f:
            r = json.loads(line)
            if r.get("type") == "state" and r.get("battle_ms") is not None and len(r.get("players", {})) == 2:
                states.append(r)
    return cards, states


def card_info(cards, cid):
    c = cards.get(str(cid))
    if not c:
        return None, None, ""
    form = {13: "evolved", 203: "hero"}.get(cid // 1000000, "")
    try:
        cost = int(c["elixir"])
    except (ValueError, TypeError):
        cost = None
    return base_name(c["name"]), cost, form


def extract_plays(cards, states, window_ms=300):
    first = {}
    for s in states:
        for u in s["units"]:
            if u["id"] not in first and u["card"] > 0:
                first[u["id"]] = (s["battle_ms"], u)
    by_time = sorted(first.values(), key=lambda v: v[0])
    plays, prev = [], None
    for s in states:
        if prev is not None:
            for team in (BLUE, RED):
                p0, p1 = prev["players"][str(team)], s["players"][str(team)]
                n = p1["cards_played"] - p0["cards_played"]
                if n <= 0:
                    continue
                spent = round(p1["elixir_spent"] - p0["elixir_spent"])
                lo, hi = prev["battle_ms"], s["battle_ms"] + window_ms
                cand = []
                for ms, u in by_time:
                    if not lo < ms <= hi or u["team"] != team:
                        continue
                    name, cost, form = card_info(cards, u["card"])
                    if name is None:
                        continue
                    if u["kind"] == "unit" or u["card"] // 1000000 == 28:
                        if (name, form) not in [(c["card"], c["form"]) for c in cand]:
                            cand.append({"card": name, "cost": cost, "form": form,
                                         "rank": (0 if u["kind"] == "unit" else 1, abs(ms - s["battle_ms"]))})
                cand.sort(key=lambda c: c["rank"])
                chosen = pick(cand, n, spent)
                for c in chosen:
                    if c["card"] == "?" and c["cost"] is not None:
                        shown = [card_info(cards, x) for x in p1.get("cards_seen", []) if x // 1000000 == 28]
                        match = [x for x in shown if x[1] == c["cost"]]
                        if len(match) == 1:
                            c.update(card=match[0][0], sure=True, how="by cost: no object seen")
                for c in chosen:
                    plays.append({"ms": s["battle_ms"], "team": team, "card": c["card"], "cost": c["cost"],
                                  "form": c["form"], "sure": c["sure"]})
        prev = s
    return plays


def pick(cand, n, spent):
    from itertools import combinations
    for combo in combinations(cand, n):
        if sum(c["cost"] or 0 for c in combo) == spent:
            return [dict(c, sure=True) for c in combo]
    out = [dict(c, sure=False) for c in cand[:n]]
    while len(out) < n:
        out.append({"card": "?", "cost": spent if n == 1 else None, "form": "", "sure": False})
    return out


class Tracker:

    def __init__(self, deck=None):
        self.deck = list(deck) if deck else None
        self.played = []

    def play(self, card):
        self.played.append(card)

    def view(self):
        seen = []
        for c in self.played:
            if c != "?" and c not in seen:
                seen.append(c)
        known = list(self.deck) if self.deck else seen
        k = len(self.played)
        tail = self.played[-4:]
        out = {"plays": k, "deck_known": known, "deck_unknown": max(0, 8 - len(known))}
        if k >= 4 and "?" not in tail:
            out["queue"] = tail
            out["hand"] = [c for c in known if c not in tail]
            out["hand_unknown"] = 4 - len(out["hand"])
            out["next"] = tail[0]
            out["certain"] = out["hand_unknown"] == 0
        else:
            recent = [c for c in tail if c != "?"]
            out["queue"] = ["?"] * (4 - len(recent)) + recent
            out["hand_candidates"] = [c for c in known if c not in recent]
            out["hand"] = []
            out["hand_unknown"] = 4
            out["next"] = None
            out["certain"] = False
        return out


def recorded_deck(states):
    deck = []
    for s in states:
        me = s["players"].get(str(BLUE), {})
        if me.get("deck"):
            return [x["card"] for x in me["deck"]]
        for c in (me.get("hand") or []) + [me.get("next")]:
            if c and c not in deck:
                deck.append(c)
    return deck


def read_view(state, view, deck=()):
    me = state["players"].get(str(BLUE), {})
    if not me.get("hand"):
        return view
    hand, nxt = list(me["hand"]), me.get("next")
    known = list(deck) or list(view.get("deck_known", []))
    for c in hand + ([nxt] if nxt else []):
        if c not in known:
            known.append(c)
    queue = view.get("queue") if view.get("plays", 0) >= 4 else None
    if not queue or "?" in queue or queue[0] != nxt or any(c in hand for c in queue):
        queue = ([nxt] if nxt else []) + [c for c in known if c not in hand and c != nxt][:3]
    return {"plays": max(4, view.get("plays", 0)), "deck_known": known, "deck_unknown": max(0, 8 - len(known)),
            "queue": queue, "hand": hand, "hand_unknown": 0, "next": nxt, "certain": True, "read": True}


def describe(v, who):
    if v["certain"]:
        return f"{who}: hand {v['hand']}  next {v['next']}  queue {v['queue']}"
    if v["plays"] >= 4:
        return (f"{who}: hand {v['hand']} + {v['hand_unknown']} unseen card(s)  next {v['next']}  queue {v['queue']}"
                f"  ({v['deck_unknown']} of the deck never seen)")
    return (f"{who}: only {v['plays']} play(s) so far - hand is 4 of {v['hand_candidates']}"
            + (f" or of {v['deck_unknown']} unseen card(s)" if v["deck_unknown"] else "") + f"  queue {v['queue']}")


def state_at(states, ms):
    return min(states, key=lambda s: abs(s["battle_ms"] - ms))


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("dump")
    ap.add_argument("--at", type=int, help="battle clock in ms")
    ap.add_argument("--blue-deck", help="Blue's 8 cards, comma separated, names as in gamedata/cards.json")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args()

    cards, states = load(a.dump)
    plays = extract_plays(cards, states)
    if a.blue_deck:
        blue_deck = [c.strip() for c in a.blue_deck.split(",")]
    else:
        blue_deck = []
        for p in plays:
            if p["team"] == BLUE and p["card"] != "?" and p["card"] not in blue_deck:
                blue_deck.append(p["card"])
    has_hand = any(st["players"].get(str(BLUE), {}).get("hand") for st in states)
    if has_hand and not a.blue_deck:
        blue_deck = recorded_deck(states)
        print("Blue's hand was recorded in this dump: Blue's lines below use it, not the reconstruction")
    note = "" if len(blue_deck) == 8 else f"  (only {len(blue_deck)} known: Blue never played the rest; pass --blue-deck)"
    print(f"{len(states)} states, {len(plays)} plays ({sum(p['team'] == BLUE for p in plays)} Blue, "
          f"{sum(p['team'] == RED for p in plays)} Red), {sum(not p['sure'] for p in plays)} unsure")
    print(f"Blue's deck: {blue_deck}{note}")
    final = {t: states[-1]["players"][str(t)]["cards_played"] for t in (BLUE, RED)}
    for t, name in ((BLUE, "Blue"), (RED, "Red")):
        got = sum(p["team"] == t for p in plays)
        if got != final[t]:
            print(f"WARNING: {name} played {final[t]} cards by the game's counter but {got} were logged")

    trackers = {BLUE: Tracker(blue_deck if len(blue_deck) == 8 else None), RED: Tracker()}
    if not trackers[BLUE].deck:
        trackers[BLUE].deck = None
    out_rows = []
    for p in plays:
        if a.at is not None and p["ms"] > a.at:
            break
        trackers[p["team"]].play(p["card"])
        nxt_blue = next((q["ms"] for q in plays if q["team"] == BLUE and q["ms"] > p["ms"]), None)
        when = p["ms"] + 1000 if nxt_blue is None else min(p["ms"] + 1000, nxt_blue - 50)
        row = dict(p, blue=read_view(state_at(states, max(when, p["ms"])), trackers[BLUE].view(), blue_deck),
                   red=trackers[RED].view())
        out_rows.append(row)
        if a.at is None:
            who = "Blue" if p["team"] == BLUE else "Red "
            form = f" ({p['form']})" if p["form"] else ""
            print(f"\n{p['ms'] / 1000:7.2f}s  {who} plays {p['card']}{form}  [{p['cost']} elixir]{'' if p['sure'] else '  UNSURE'}")
            print("   " + describe(row["blue"], "Blue"))
            print("   " + describe(row["red"], "Red "))
    if a.at is not None:
        print(f"\nat {a.at / 1000:.2f}s:")
        print("   " + describe(read_view(state_at(states, a.at), trackers[BLUE].view(), blue_deck), "Blue"))
        print("   " + describe(trackers[RED].view(), "Red "))
    if a.json:
        with open(Path(a.dump) / "plays.jsonl", "w", encoding="utf-8") as f:
            for r in out_rows:
                f.write(json.dumps(r) + "\n")
        print(f"\nwrote {Path(a.dump) / 'plays.jsonl'}")


if __name__ == "__main__":
    main()
