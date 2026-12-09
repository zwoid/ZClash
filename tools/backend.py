import argparse
import json
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import auto_placer
import crscan
import dumper
import overlay
import setup_check
import viewer


import paths

ROOT = paths.ROOT
SETTINGS_FILE = paths.DATA / "ui_settings.json"

LAYOUT = "training"
DEFAULTS = {
    "theme": "iris",
    "input_mode": "mouse",
    "method": "click",
    "tap_gap_ms": 110,
    "tap_gap_jitter_ms": 0,
    "idle_taps_per_min": 0.0,
    "emotes_per_min": 0.0,
    "emote_gl": False,
    "emote_gg": False,
    "emote_quiet_losing": True,
    "drag_ms": 180,
    "cooldown_s": 2.5,
    "settle_s": 0.35,
    "max_age_s": 6.0,
    "dry_run": False,
    "model": "general",
    "decisions_per_s": 2,
    "ahead_troops_s": 0.0,
    "ahead_spells_s": 0.0,
    "auto_rematch": False,
    "overlay_dig": False,
    "dig_from_memory": False,
    "rematch_delay_s": 5.0,
    "rematch_limit_h": 0.0,
    "arm_vk": 0x77,
    "arm_key": "F8",
    "tap_burst_max": 3,
    "tap_gap_min_ms": 70,
    "tap_gap_max_ms": 160,
    "arrow_1": "#ffd34d",
    "arrow_2": "#ffa05c",
    "arrow_3": "#ff7a8a",
    "arrow_width": 1.0,
    "arrow_labels": True,
    "placed_label": True,
    "overlay_opacity": 100,
    "overlay_style": "legacy",
    "arrow_placed": "#40e080",
    "theme_panel": "#101218",
    "theme_accent": "#40e080",
}
KEEP_ON_RESET = ("theme", "model", "decisions_per_s", "arm_vk", "arm_key")


def hex_rgb(v, default):
    v = str(v).strip().lstrip("#")
    try:
        if len(v) != 6:
            raise ValueError
        return tuple(int(v[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return hex_rgb(default, "#ffffff")


def apply_overlay_style(cfg):
    cols = ["#%02x%02x%02x" % hex_rgb(cfg.get(k), DEFAULTS[k]) for k in ("arrow_1", "arrow_2", "arrow_3")]
    overlay.COLOURS[:] = cols
    overlay.KEY_NAME = str(cfg.get("arm_key") or "F8")
    try:
        import overlay_draw
    except Exception:
        return
    overlay_draw.STEP_RGB[:] = [hex_rgb(c, "#ffffff") for c in cols]
    overlay_draw.WIDTH = min(3.0, max(0.4, float(cfg.get("arrow_width", 1.0))))
    overlay_draw.LABELS = bool(cfg.get("arrow_labels", True))
    overlay_draw.PLACED_LABEL = bool(cfg.get("placed_label", True))
    overlay_draw.OPACITY = min(1.0, max(0.2, float(cfg.get("overlay_opacity", 100)) / 100.0))
    overlay_draw.KEY_NAME = overlay.KEY_NAME
    overlay_draw.STYLE = cfg.get("overlay_style") if cfg.get("overlay_style") in overlay_draw.STYLES else "legacy"
    overlay_draw.PLACED[0] = hex_rgb(cfg.get("arrow_placed"), DEFAULTS["arrow_placed"])
    overlay_draw.set_theme(hex_rgb(cfg.get("theme_panel"), DEFAULTS["theme_panel"]), hex_rgb(cfg.get("theme_accent"), DEFAULTS["theme_accent"]))

BRAIN_FILE = paths.DATA / "brain.json"
MODELS = {
    "general": ("Generalist", None),
    "minion_giant": ("Minion Giant", "H-minion-giant-28-lightning-v3634.pt"),
    "furnace_graveyard_delay": ("Furnace Graveyard (delay-trained)", "Z-furnace-graveyard-delay-r300.pt"),
    "logbait_delay": ("Logbait (delay-trained)", "Z-logbait-delay-r300.pt"),
    "giant_graveyard_delay": ("Giant Graveyard (delay-trained)", "Z-giant-graveyard-delay-r300.pt"),
    "miner_balloon_delay": ("Miner Balloon (delay-trained)", "Z-miner-balloon-delay-r300.pt"),
    "miner_rocket_delay": ("Miner Rocket (delay-trained)", "Z-miner-rocket-delay-r300.pt"),
}
MODEL_DECKS = {
    "minion_giant": ["Bats+evo", "IceWizard+hero", "Cannon+evo", "MinionGiant", "Knight", "Skeletons", "BarbLog", "Lightning"],
    "furnace_graveyard": ["FirespiritHut+evo", "IceWizard+hero", "Knight+evo", "Graveyard", "GoblinHut", "Skeletons", "BarbLog", "Poison"],
    "logbait_delay": ["GoblinBarrel+evo", "Knight+hero", "Princess+evo", "IceSpirits", "InfernoTower", "GoblinGang", "Log", "Rocket"],
    "giant_graveyard_delay": ["Witch+evo", "Bowler+hero", "Snowball+evo", "Giant", "Graveyard", "MiniSparkys", "SkeletonWarriors", "Arrows"],
    "miner_balloon_delay": ["Musketeer+evo", "Balloon+hero", "Snowball+evo", "Miner", "IceGolemite", "BombTower", "Skeletons", "BarbLog"],
    "miner_rocket_delay": ["Tesla+evo", "Knight+hero", "Skeletons+evo", "Miner", "Rocket", "ElectroSpirit", "RoyalDelivery", "Log"],
}
MODEL_DECKS["furnace_graveyard_delay"] = MODEL_DECKS["furnace_graveyard"]


def model_path(key):
    fname = MODELS.get(key, MODELS["general"])[1]
    return paths.model_file(fname) if fname else None


def model_available(key):
    p = model_path(key)
    return p is None or p.exists()


def write_brain(cfg):
    try:
        b = json.loads(BRAIN_FILE.read_text(encoding="utf-8"))
    except Exception:
        b = {}
    path = model_path(cfg.get("model"))
    if path is None:
        b.pop("fish", None)
    else:
        b["fish"] = str(path)
    b["fish_decide_ms"] = 250 if int(cfg.get("decisions_per_s", 2)) == 4 else 500
    b["fish_ahead_ms"] = int(round(float(cfg.get("ahead_troops_s", 0.0)) * 1000))
    b["fish_ahead_spell_ms"] = int(round(float(cfg.get("ahead_spells_s", 0.0)) * 1000))
    BRAIN_FILE.write_text(json.dumps(b, indent=2), encoding="utf-8")


def load_settings():
    cfg = dict(DEFAULTS)
    try:
        if SETTINGS_FILE.exists():
            saved = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            if isinstance(saved, dict):
                cfg.update({k: v for k, v in saved.items() if k in DEFAULTS})
    except Exception:
        pass
    if cfg.get("theme") not in ("iris", "aurora", "mono"):
        cfg["theme"] = "iris"
    if cfg.get("model") == "furnace_graveyard":
        cfg["model"] = "furnace_graveyard_delay"
    if cfg.get("model") not in MODELS or not model_available(cfg["model"]):
        cfg["model"] = "general"
    cfg["decisions_per_s"] = 4 if cfg.get("decisions_per_s") == 4 else 2
    cfg["cooldown_s"] = max(auto_placer.LAND_WAIT_S, float(cfg.get("cooldown_s", 2.5)))
    return cfg


def save_settings(cfg):
    try:
        SETTINGS_FILE.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    except Exception:
        pass


class Backend:
    def __init__(self, *, replay=None, start_s=0.0, speed=1.0):
        overlay.dpi_aware()
        self.replay = replay
        self.cfg = load_settings()
        if self.replay:
            self.cfg["dry_run"] = True
        dumper.DIG_TARGET = bool(self.cfg.get("dig_from_memory"))
        overlay.SHOW_DIG = bool(self.cfg.get("overlay_dig"))
        apply_overlay_style(self.cfg)
        write_brain(self.cfg)

        self._lock = threading.Lock()
        self._out_lock = threading.Lock()
        self._tk_q = queue.Queue()
        self._logs = []
        self._log_seq = 0
        self._sent_log_seq = 0
        self._crmem_ok = False
        self._crmem_busy = False
        self._setup_problem = None
        self._overlay_on = False
        self._overlay_win = None
        self._stop = threading.Event()

        layouts = overlay.load_layouts()

        self.src = viewer.Source(None, use_sim=True, replay=replay, start_s=start_s, speed=speed)

        lay = layouts.get(LAYOUT) or {
            "arena": [[9000, 3000, 0.5, 0.25], [3500, 6500, 0.25, 0.32], [14500, 6500, 0.75, 0.32],
                      [3500, 25500, 0.25, 0.70], [14500, 25500, 0.75, 0.70], [9000, 29000, 0.5, 0.77]],
            "cards": [[0.2, 0.91], [0.33, 0.91], [0.46, 0.91], [0.59, 0.91]],
        }
        backend = auto_placer.build_backend(
            self.cfg["input_mode"], self.cfg["method"],
            drag_ms=int(self.cfg["drag_ms"]),
            tap_gap_ms=int(self.cfg["tap_gap_ms"]),
            tap_gap_jitter_ms=int(self.cfg.get("tap_gap_jitter_ms", 0)),
            dry_run=bool(self.cfg["dry_run"]),
        )
        self.placer = auto_placer.AutoPlacer(
            self.src, lay, overlay.Mapping(lay["arena"]), backend,
            dry_run=bool(self.cfg["dry_run"]),
            paused=True,
            max_age_s=float(self.cfg["max_age_s"]),
            cooldown_s=float(self.cfg["cooldown_s"]),
            settle_s=float(self.cfg["settle_s"]),
            on_log=self.log,
        )
        self.placer.configure(auto_rematch=bool(self.cfg["auto_rematch"]), rematch_delay_s=float(self.cfg["rematch_delay_s"]),
                              idle_taps_per_min=float(self.cfg.get("idle_taps_per_min", 0)), emotes_per_min=float(self.cfg.get("emotes_per_min", 0)),
                              **{k: bool(self.cfg.get(k, DEFAULTS[k])) for k in ("emote_gl", "emote_gg", "emote_quiet_losing")},
                              **{k: self.cfg.get(k, DEFAULTS[k]) for k in ("arm_vk", "arm_key", "tap_burst_max", "tap_gap_min_ms", "tap_gap_max_ms")})
        self.placer.start()
        self.log(f"[init] {self.cfg['input_mode']} / {self.cfg['method']} | paused ({self.cfg['arm_key']} to arm)")
        threading.Thread(target=self._crmem_probe_loop, daemon=True).start()

    def emit(self, obj):
        line = json.dumps(obj, separators=(",", ":")) + "\n"
        with self._out_lock:
            try:
                sys.stdout.write(line)
                sys.stdout.flush()
            except OSError:
                self.request_shutdown()

    def log(self, msg):
        ts = time.strftime("%H:%M:%S")
        with self._lock:
            self._log_seq += 1
            self._logs.append({"seq": self._log_seq, "text": f"{ts}  {msg}"})
        if not paths.LOGS_ON:
            return
        try:
            d = paths.LOGS
            d.mkdir(exist_ok=True)
            with open(d / "app.log", "a", encoding="utf-8") as f:
                f.write(f"{time.strftime('%Y-%m-%d')} {ts}  {msg}" + chr(10))
        except Exception:
            pass
            if len(self._logs) > 250:
                self._logs = self._logs[-200:]

    def _crmem_probe_loop(self):
        lost_at, tried_at = None, 0.0
        if not self.replay:
            tried_at = time.monotonic()
            self._launch_crmem()
            while self._crmem_busy and not self._stop.is_set():
                self._stop.wait(0.3)
        while not self._stop.is_set():
            ok = True if self.replay else bool(crscan.alive())
            if ok and not self.replay:
                try:
                    ok = "alive=false" not in crscan.text("status").splitlines()[0]
                except Exception:
                    ok = False
            self._crmem_ok = ok and not self._setup_problem
            now = time.monotonic()
            if self._crmem_ok:
                lost_at = None
            elif not self._crmem_busy:
                lost_at = lost_at or now
                if now - lost_at >= 4 and now - tried_at >= 12:
                    tried_at = now
                    self._launch_crmem()
            self._stop.wait(2.0)

    def _rebuild_backend(self):
        backend = auto_placer.build_backend(
            self.cfg["input_mode"], self.cfg["method"],
            drag_ms=int(self.cfg["drag_ms"]),
            tap_gap_ms=int(self.cfg["tap_gap_ms"]),
            tap_gap_jitter_ms=int(self.cfg.get("tap_gap_jitter_ms", 0)),
            dry_run=bool(self.cfg["dry_run"]),
        )
        self.placer.configure(backend=backend, dry_run=bool(self.cfg["dry_run"]))

    def update_settings(self, patch, reload_calibration=False):
        be_keys = {"input_mode", "method", "tap_gap_ms", "tap_gap_jitter_ms", "drag_ms", "dry_run"}
        ap_keys = {"cooldown_s", "settle_s", "max_age_s", "auto_rematch", "rematch_delay_s", "idle_taps_per_min", "emotes_per_min", "emote_gl", "emote_gg", "emote_quiet_losing",
                   "arm_vk", "arm_key", "tap_burst_max", "tap_gap_min_ms", "tap_gap_max_ms"}
        ov_keys = {"arrow_1", "arrow_2", "arrow_3", "arrow_width", "arrow_labels", "placed_label", "overlay_opacity", "arm_key", "overlay_style", "arrow_placed", "theme_panel", "theme_accent"}
        changed_be = False
        ap_upd = {}
        with self._lock:
            for k, v in patch.items():
                if k not in DEFAULTS:
                    continue
                if k == "dry_run" and self.replay:
                    continue
                if k == "method":
                    v = auto_placer.normalize_method(v)
                if k in ("tap_gap_ms", "tap_gap_jitter_ms", "drag_ms"):
                    v = int(round(float(v)))
                elif k == "dry_run":
                    v = bool(v)
                elif k in ("auto_rematch", "emote_gl", "emote_gg", "emote_quiet_losing", "arrow_labels", "placed_label"):
                    v = bool(v)
                elif k in ("arm_vk", "tap_burst_max", "tap_gap_min_ms", "tap_gap_max_ms", "overlay_opacity"):
                    v = int(round(float(v)))
                elif k == "arm_key":
                    v = str(v)[:16] or "F8"
                elif k == "overlay_style":
                    v = v if v in ("legacy", "glow", "comet", "minimal") else "legacy"
                elif k in ("arrow_1", "arrow_2", "arrow_3", "arrow_placed", "theme_panel", "theme_accent"):
                    v = "#%02x%02x%02x" % hex_rgb(v, DEFAULTS[k])
                elif k == "dig_from_memory":
                    v = bool(v)
                    dumper.DIG_TARGET = v
                elif k == "overlay_dig":
                    v = bool(v)
                    overlay.SHOW_DIG = v
                elif k == "rematch_limit_h":
                    v = min(12.0, max(0.0, float(v)))
                    self._rm_clock = None
                elif k in ("ahead_troops_s", "ahead_spells_s"):
                    v = min(2.5, max(0.0, float(v)))
                elif k == "model":
                    v = v if v in MODELS else "general"
                elif k == "decisions_per_s":
                    v = 4 if int(float(v)) == 4 else 2
                elif k not in ("theme", "input_mode", "method", "overlay_style", "arrow_placed", "theme_panel", "theme_accent"):
                    v = float(v)
                self.cfg[k] = v
                if k in be_keys:
                    changed_be = True
                if k in ap_keys:
                    ap_upd[k] = v
            if reload_calibration:
                lay = overlay.load_layouts().get(LAYOUT)
                if lay:
                    ap_upd["layout"] = lay
                    ap_upd["mapping"] = overlay.Mapping(lay["arena"])
                    self._tk_q.put(("set_layout", LAYOUT))
            cfg_copy = dict(self.cfg)
        if changed_be:
            self._rebuild_backend()
        if "ahead_troops_s" in patch or "ahead_spells_s" in patch:
            write_brain(cfg_copy)
        if ov_keys & set(patch):
            apply_overlay_style(cfg_copy)
        if ap_upd:
            self.placer.configure(**ap_upd)
        if not self.replay:
            save_settings(cfg_copy)
        return cfg_copy

    def handle_action(self, action, data):
        if action == "toggle_arm":
            self.placer.toggle_pause()
        elif action == "toggle_dry":
            if self.replay:
                self.log("[auto] dry-run stays ON during --replay")
            else:
                cur = not bool(self.cfg["dry_run"])
                self.update_settings({"dry_run": cur})
                self.log(f"[auto] dry-run {'ON' if cur else 'OFF'}")
        elif action in ("toggle_model", "toggle_rate"):
            if action == "toggle_model":
                keys = [k for k in MODELS if model_available(k)]
                nxt = keys[(keys.index(self.cfg["model"]) + 1) % len(keys)] if self.cfg["model"] in keys else "general"
                cfg = self.update_settings({"model": nxt})
                self.log(f"[model] {MODELS[nxt][0]}" + ("" if nxt == "general" else " (only for its own deck)") + ", restarting the model...")
            else:
                cfg = self.update_settings({"decisions_per_s": 2 if int(self.cfg["decisions_per_s"]) == 4 else 4})
                self.log(f"[model] {cfg['decisions_per_s']} decisions per second, restarting the model...")
            write_brain(cfg)
            self.src.brain.restart_model()
        elif action == "set_model":
            name = data.get("name")
            if name in MODELS and name != self.cfg["model"] and model_available(name):
                cfg = self.update_settings({"model": name})
                self.log(f"[model] {MODELS[name][0]}" + ("" if name == "general" else " (only for its own deck)") + ", restarting the model...")
                write_brain(cfg)
                self.src.brain.restart_model()
        elif action == "toggle_overlay_dig":
            cur = not bool(self.cfg.get("overlay_dig"))
            self.update_settings({"overlay_dig": cur})
            self.log(f"[overlay] Miner / Drill landing mark {'ON' if cur else 'OFF'}")
        elif action == "toggle_dig":
            cur = not bool(self.cfg.get("dig_from_memory"))
            self.update_settings({"dig_from_memory": cur})
            self.log("[model] Miner / Drill landing spot: read from memory" if cur
                     else "[model] Miner / Drill landing spot: guessed from the visible trail")
        elif action == "toggle_rematch":
            cur = not bool(self.cfg["auto_rematch"])
            self.update_settings({"auto_rematch": cur})
            self.log(f"[rematch] auto rematch {'ON' if cur else 'OFF'}"
                     + ("" if not cur or self.placer.rematch_spot or self.placer.rematch_steps
                        else " - mark the button or record the steps first"))
        elif action == "record_rematch":
            if self.placer._rec:
                self.placer.stop_recording()
            else:
                self.placer.start_recording()
        elif action in ("toggle_remote", "remote_set"):
            self._phone_action(action, data)
        elif action == "mark_rematch":
            self.log("[rematch] put the pointer on the game's rematch button: marking in 3 seconds...")

            def later():
                time.sleep(3.0)
                self.placer.mark_rematch_spot()
            threading.Thread(target=later, daemon=True).start()
        elif action in ("toggle_emote_gl", "toggle_emote_gg", "toggle_emote_quiet_losing"):
            k = action[len("toggle_"):]
            cur = not bool(self.cfg.get(k, DEFAULTS[k]))
            self.update_settings({k: cur})
            name = {"emote_gl": "good luck at the start", "emote_gg": "good game at the end", "emote_quiet_losing": "no random emotes while behind"}[k]
            need = {"emote_gl": "good_luck", "emote_gg": "good_game"}.get(k)
            miss = cur and need and not (self.placer.emote.get("button") and self.placer.emote.get(need))
            self.log(f"[emote] {name}: {'ON' if cur else 'OFF'}" + (" - place its point and the emote button in Calibrate first" if miss else ""))
        elif action in ("mark_emote_button", "mark_emote", "clear_emotes"):
            which = {"mark_emote_button": "button", "mark_emote": "emote", "clear_emotes": "clear"}[action]
            if which == "clear":
                self.placer.mark_emote_spot("clear")
            else:
                self.log("[emote] put the pointer on " + ("the game's emote button" if which == "button" else "an emote in the open emote panel")
                         + ": marking in 3 seconds...")

                def later_e():
                    time.sleep(3.0)
                    self.placer.mark_emote_spot(which)
                threading.Thread(target=later_e, daemon=True).start()
        elif action == "mark_ability":
            self.log("[auto] put the pointer on the hero's ability button in the game: marking in 3 seconds...")

            def later_a():
                time.sleep(3.0)
                self.placer.mark_ability_spot(only=True)
            threading.Thread(target=later_a, daemon=True).start()
        elif action == "toggle_logs":
            if paths.DEBUG:
                self.log("[logs] this copy always saves its logs")
            else:
                on = paths.set_logs(not paths.LOGS_ON)
                self.log(f"[logs] saving logs {'ON' if on else 'OFF'}" + (f" - in {paths.LOGS}" if on else ""))
        elif action == "open_logs":
            try:
                paths.LOGS.mkdir(exist_ok=True)
                os.startfile(str(paths.LOGS))
            except Exception as e:
                self.log(f"[logs] could not open the folder: {e}")
        elif action == "toggle_overlay":
            self._tk_q.put(("toggle_overlay", None))
        elif action == "reset_defaults":
            reset = dict(DEFAULTS, **{k: self.cfg[k] for k in KEEP_ON_RESET})
            if self.replay:
                reset["dry_run"] = True
            out = self.update_settings(reset)
            self.log("[init] reset settings to defaults")
            self.emit({"type": "sync", "settings": out})
            return
        elif action == "clear_log":
            with self._lock:
                self._logs.clear()
        elif action == "calibrate":
            self._launch_calibrate()
        elif action == "start_crmem":
            self._launch_crmem()

    def _launch_calibrate(self):
        name = LAYOUT
        was_on = self._overlay_on
        if was_on:
            self._tk_q.put(("stop_overlay", None))
        self.placer.set_paused(True)
        self.log("[calibrate] drag the points onto their places, then Save")

        def run():
            try:
                subprocess.run(
                    [sys.executable, "-W", "ignore", str(ROOT / "tools" / "overlay.py"), "--calibrate", name],
                    check=False,
                    stdin=subprocess.DEVNULL,
                )
            finally:
                lays = overlay.load_layouts()
                self.placer.reload_spots()
                if name in lays:
                    self.update_settings({}, reload_calibration=True)
                    self.log("[calibrate] saved & reloaded")
                if was_on:
                    self._tk_q.put(("start_overlay", None))

        threading.Thread(target=run, daemon=True).start()

    def _launch_crmem(self):
        if self._crmem_busy:
            return
        self._crmem_busy = True

        def run():
            try:
                problem = setup_check.ensure(self.log)
            except Exception as e:
                problem = f"Setup failed: {e}"
            if problem != self._setup_problem:
                self.log("[setup] " + (problem or "ready: LDPlayer, root, game and memory helper all found"))
            self._setup_problem = problem
            self._crmem_busy = False

        threading.Thread(target=run, daemon=True).start()

    def _rematch_clock(self):
        now = time.monotonic()
        last, self._rm_clock = getattr(self, "_rm_clock", None), now
        with self._lock:
            left = float(self.cfg.get("rematch_limit_h", 0.0))
            if not self.cfg.get("auto_rematch") or left <= 0 or last is None:
                return
            left = max(0.0, left - (now - last) / 3600.0)
            self.cfg["rematch_limit_h"] = left
            out = left <= 0
            cfg_copy = dict(self.cfg)
        if out:
            self.update_settings({"auto_rematch": False, "rematch_limit_h": 0.0})
            self.log("[rematch] time limit reached: auto rematch OFF (the battle in progress is played out)")
        elif now - getattr(self, "_rm_saved", 0.0) >= 60 and not self.replay:
            self._rm_saved = now
            save_settings(cfg_copy)

    def snapshot(self, since=None):
        if since is None:
            self._rematch_clock()
        st = self.src.state
        brain = self.src.brain
        ps = self.placer.get_status()
        has_battle = st is not None and st.get("battle_ms") is not None
        p1 = (st.get("players", {}).get("1") or {}) if has_battle else {}
        live_hand = p1.get("hand") or []
        has_hud = bool(has_battle and len(live_hand) == 4)
        sim_note = self._setup_problem or brain.advice_note or ""
        sim_ok = ("starting" not in sim_note.lower()) and ("missing" not in sim_note.lower())
        adv = brain.advice

        tel = {"has_battle": has_battle, "status": self.src.status}
        if has_battle:
            ms = st["battle_ms"]
            hand = list(live_hand or (brain.views.get(1) or {}).get("hand") or [])
            nxt = p1.get("next") or (brain.views.get(1) or {}).get("next") or "-"
            steps, _ = viewer.live_plan(brain, ms)
            plan_first = steps[0][1]["card"] if steps else None
            plan_rest = [s["card"] for _, s in steps[1:]]
            if steps:
                desc = "  ->  ".join(
                    f"{k + 1} {s['card']} ({s['x']/1000:.1f},{s['y']/1000:.1f})"
                    + (f" +{s['tick']/20:.1f}s" if s.get("tick", 0) >= 10 else "")
                    for k, s in steps[:2]
                )
                plan_text = f"Plays: {desc}"
            else:
                plan_text = "Waiting"
            tel.update(
                ms=ms, elixir=float(p1.get("elixir", 0.0)), hand=hand, next=nxt,
                plan_first=plan_first, plan_rest=plan_rest, plan_text=plan_text,
            )

        with self._lock:
            if since is None:
                new_logs = [x["text"] for x in self._logs if x["seq"] > self._sent_log_seq]
                if self._logs:
                    self._sent_log_seq = self._logs[-1]["seq"]
            else:
                new_logs = [x["text"] for x in self._logs if x["seq"] > since][-80:]
            log_seq = self._log_seq
            settings = dict(self.cfg)

        return {
            "type": "state",
            "settings": settings,
            "pills": {"crmem": self._crmem_ok, "battle": has_battle, "sim": sim_ok, "hud": has_hud},
            "crmem_busy": self._crmem_busy,
            "overlay_on": self._overlay_on,
            "placer": ps,
            "sim_note": sim_note,
            "rematch_marked": bool(self.placer.rematch_spot),
            "remote": self._phone_state(),
            "emote_button_marked": bool(self.placer.emote.get("button")),
            "emotes_marked": len(self.placer.emote.get("emotes") or []),
            "logs_on": bool(paths.LOGS_ON),
            "ability_marked": bool((self.placer.layout or {}).get("abilities")),
            "model_name": MODELS.get(settings.get("model"), MODELS["general"])[0],
            "models": [{"key": k, "name": n, "cards": MODEL_DECKS.get(k, []), "ok": model_available(k)} for k, (n, _) in MODELS.items()],
            "spots": {"towers": len((self.placer.layout or {}).get("arena") or []), "cards": len((self.placer.layout or {}).get("cards") or []),
                      "abilities": len((self.placer.layout or {}).get("abilities") or []),
                      "emote_button": bool(self.placer.emote.get("button")), "good_luck": bool(self.placer.emote.get("good_luck")),
                      "good_game": bool(self.placer.emote.get("good_game")), "emotes": len(self.placer.emote.get("emotes") or []),
                      "rematch": bool(self.placer.rematch_spot), "rematch_picture": self.placer.rematch_patch is not None,
                      "rematch_steps": len(self.placer.rematch_steps), "recording": bool(self.placer._rec)},
            "telemetry": tel,
            "logs": new_logs,
            "log_seq": log_seq,
        }

    def _phone_conf(self):
        import remote as phone
        r = getattr(self, "_remote", None)
        if r is not None:
            return r.conf
        if getattr(self, "_phone_cache", None) is None:
            self._phone_cache = phone.load_conf()
        return self._phone_cache

    def _phone_state(self):
        try:
            c = self._phone_conf()
        except Exception:
            return {"on": False, "urls": []}
        r = getattr(self, "_remote", None)
        on = bool(r and c.get("on") and not r.stop.is_set())
        out = {k: c.get(k) for k in ("size", "quality", "fps", "port")}
        out.update(on=on, urls=r.urls() if on else [])
        now = time.monotonic()
        if now - getattr(self, "_phone_win_at", 0.0) > 2.0:
            try:
                import remote as phone
                self._phone_win = phone.window_side()
            except Exception:
                self._phone_win = None
            self._phone_win_at = now
        out["window"] = self._phone_win
        return out

    def _phone_restart(self, conf):
        import remote as phone
        old = getattr(self, "_remote", None)
        if old:
            old.close()
        self._remote, self._phone_cache = None, dict(conf)
        if conf.get("on"):
            self._remote = phone.Remote(self)
            self._remote.start()

    def _phone_action(self, action, data):
        import remote as phone
        conf = dict(self._phone_conf())
        if action == "toggle_remote":
            conf["on"] = not conf.get("on")
            phone.save_conf(conf)
            self._phone_restart(conf)
            self.log("[remote] phone page ON" if conf["on"] else "[remote] phone page OFF")
        elif action == "remote_set":
            key, value = data.get("key"), data.get("value")
            if key in phone.PICTURE_LIMITS:
                lo, hi = phone.PICTURE_LIMITS[key]
                conf[key] = int(min(max(float(value), lo), hi))
                phone.save_conf(conf)
                r = getattr(self, "_remote", None)
                if r is not None:
                    r.conf[key] = conf[key]
                self._phone_cache = None if r is not None else conf
                phone.apply_picture(conf)

    def request_shutdown(self):
        self._stop.set()
        self._tk_q.put(("shutdown", None))

    def _stdin_loop(self):
        try:
            for raw in sys.stdin:
                line = raw.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except Exception:
                    continue
                cmd = msg.get("cmd")
                if cmd == "settings":
                    self.update_settings(msg.get("data") or {})
                elif cmd == "action":
                    self.handle_action(msg.get("action"), msg)
                elif cmd == "quit":
                    break
        finally:
            self.request_shutdown()

    def _push_loop(self):
        while not self._stop.is_set():
            self.emit(self.snapshot())
            self._stop.wait(0.14)

    def run(self, auto_overlay=True):
        threading.Thread(target=self._stdin_loop, daemon=True).start()
        threading.Thread(target=self._push_loop, daemon=True).start()
        if not self.replay:
            try:
                import remote
                self._remote = remote.Remote(self)
                self._remote.start()
            except Exception as e:
                self.log(f"[remote] phone page not started: {e}")

        root = tk.Tk()
        root.withdraw()

        def start_ovl():
            if self._overlay_win is not None:
                return
            name = LAYOUT
            if name not in overlay.load_layouts():
                self.log("[overlay] not calibrated yet: open the calibrator first")
                return
            if not overlay.render_rect():
                self.log("[overlay] LDPlayer window not found")
                return
            try:
                win, _cv = overlay.attach(root, self.src, name, placer=self.placer)
                self._overlay_win = win
                self._overlay_on = True
                self.log("[overlay] attached")
            except BaseException as e:
                self.log(f"[overlay] failed: {e}")

        def stop_ovl():
            if self._overlay_win is not None:
                try:
                    self._overlay_win.close_overlay()
                except Exception:
                    pass
                self._overlay_win = None
                self._overlay_on = False
                self.log("[overlay] detached")

        if auto_overlay and not self.replay and overlay.render_rect():
            start_ovl()

        def pump():
            if self._overlay_win is not None and not self._overlay_win.winfo_exists():
                self._overlay_win = None
                self._overlay_on = False
            while True:
                try:
                    cmd, arg = self._tk_q.get_nowait()
                except queue.Empty:
                    break
                if cmd == "start_overlay":
                    start_ovl()
                elif cmd == "stop_overlay":
                    stop_ovl()
                elif cmd == "toggle_overlay":
                    stop_ovl() if self._overlay_win is not None else start_ovl()
                elif cmd == "set_layout" and self._overlay_win is not None:
                    self._overlay_win.set_layout(arg)
                elif cmd == "shutdown":
                    stop_ovl()
                    root.destroy()
                    return
            root.after(80, pump)

        pump()
        try:
            root.mainloop()
        except KeyboardInterrupt:
            pass
        finally:
            self._stop.set()
            stop_ovl()
            self.placer.stop()
            if not self.replay:
                save_settings(self.cfg)


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--replay")
    ap.add_argument("--start", type=float, default=0.0)
    ap.add_argument("--speed", type=float, default=1.0)
    ap.add_argument("--no-auto-overlay", action="store_true")
    a = ap.parse_args()
    b = Backend(replay=a.replay, start_s=a.start, speed=a.speed)
    b.run(auto_overlay=not a.no_auto_overlay)


if __name__ == "__main__":
    main()
