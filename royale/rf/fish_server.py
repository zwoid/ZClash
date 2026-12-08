import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace

out = sys.stdout
sys.stdout = sys.stderr
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import rf_play as rf


def main():
    model = sys.argv[1] if len(sys.argv) > 1 else str(HERE / "models" / "B-general-12m-424k.pt")
    fish = rf.Fish(model, seed=int.from_bytes(os.urandom(4), "little"))
    out.write(json.dumps({"ready": True, "device": str(fish.dev)}) + "\n")
    out.flush()
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
            team = int(req.get("team", 0))
            g = SimpleNamespace(state=req["state"], names=req["names"], history=[tuple(h) for h in req.get("history", [])],
                                decks=[[], []], forms=[[], []])
            g.decks[team], g.forms[team] = list(req.get("deck") or []), list(req.get("forms") or [])
            g.can_play = lambda t: rf.Game.can_play(g, t)
            if not g.can_play(team):
                ans = {"move": None, "asked": False}
            else:
                move = fish.choose(g, team, req.get("allowed"))
                ans = {"move": list(move) if move else None, "asked": True}
        except Exception as e:
            ans = {"error": f"{type(e).__name__}: {e}"[:300]}
        out.write(json.dumps(ans) + "\n")
        out.flush()


if __name__ == "__main__":
    main()
