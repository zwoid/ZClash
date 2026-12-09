import argparse
import json
import atexit
import ctypes
import queue
import random
import re
import struct
import subprocess
import sys
import threading
import time
from ctypes import wintypes
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import crscan
import overlay


VK_F8 = 0x77
VK_F9 = 0x78
DEFAULT_SCREEN = (900, 1600)


def normalize_method(method):
    m = (method or "click").strip().lower()
    return "click" if m in ("click", "tap", "click+click") else "drag"


SPELL_NEEDS_TROOP = {"Zap", "Snowball", "Arrows", "Tornado", "Freeze", "RoyalDelivery", "Vines", "GoblinCurse",
                     "DarkMagic", "Log", "BarbLog"}
SPELL_TOWER_OK = {"Fireball", "Rocket", "Lightning", "Poison", "Earthquake", "GoblinPartyRocket"}
SPELL_ROLLS = {"Log": 11000, "BarbLog": 5000}
LAND_WAIT_S = 1.8
ABILITY_LOCK_S = 0.5

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths
import rematch_vision as vision
PLAY_LOG = paths.LOGS / "plays.jsonl"
REMATCH_FILE = paths.DATA / "rematch_spot.json"
REMATCH_RETRY_S, REMATCH_RETRIES = 8.0, 8
REMATCH_STEPS_FILE = paths.DATA / "rematch_steps.json"
INVITE_RETRY_S, INVITE_RETRIES = 30.0, 3
STEP_WAIT_S = 10.0
EMOTE_FILE = paths.DATA / "emote_spots.json"


def _log_dir():
    if not paths.LOGS_ON:
        raise OSError("no log files in a release")
    PLAY_LOG.parent.mkdir(exist_ok=True)


def spell_has_target(card, x, y, units, radius=3000):
    if card not in SPELL_NEEDS_TROOP and card not in SPELL_TOWER_OK:
        return True
    for u in units:
        if u.get("team") != 0 or u.get("x") is None or (u.get("hp") is not None and u["hp"] <= 0):
            continue
        kind = u.get("kind")
        if kind == "unit":
            dx, dy = u["x"] - x, u["y"] - y
            if card in SPELL_ROLLS:
                if abs(dx) <= 2500 and -SPELL_ROLLS[card] - 1000 <= dy <= 1500:
                    return True
            elif dx * dx + dy * dy <= radius * radius:
                return True
        elif kind in ("king_tower", "princess_tower") and card in SPELL_TOWER_OK:
            if (u["x"] - x) ** 2 + (u["y"] - y) ** 2 <= 3500 ** 2:
                return True
    return False


def parse_cost(raw):
    s = str(raw).strip() if raw is not None else ""
    return int(s) if s.isdigit() and int(s) > 0 else None


def parse_screen_arg(text):
    m = re.fullmatch(r"\s*(\d+)\s*[xX,]\s*(\d+)\s*", text or "")
    if not m:
        raise ValueError(f"invalid --screen '{text}' (expected WxH, e.g. 900x1600)")
    return int(m.group(1)), int(m.group(2))


def clamp01(v, lo=0.01, hi=0.99):
    return max(lo, min(hi, float(v)))


class DryRunInput:

    def __init__(self, screen_size=DEFAULT_SCREEN, method="click"):
        self.screen_size = tuple(screen_size)
        self.method = normalize_method(method)
        self.name = "dry-run"

    def to_pixels(self, fx, fy):
        w, h = self.screen_size
        return max(0, min(w - 1, round(fx * w))), max(0, min(h - 1, round(fy * h)))

    def place(self, cfx, cfy, tfx, tfy):
        x1, y1 = self.to_pixels(cfx, cfy)
        x2, y2 = self.to_pixels(tfx, tfy)
        return f"dry-run/{self.method} ({x1},{y1})->({x2},{y2})"

    def close(self):
        pass


class AdbInput:

    def __init__(self, adb_path=None, serial=None, method="click", drag_ms=180, tap_gap_ms=110,
                 screen_size=None, tap_gap_jitter_ms=0):
        self.adb = adb_path or crscan.ADB
        self.serial = serial or crscan.SERIAL
        self.method = normalize_method(method)
        self.drag_ms = max(60, int(drag_ms))
        self.tap_gap_ms = max(5, int(tap_gap_ms))
        self.tap_gap_jitter_ms = max(0, int(tap_gap_jitter_ms))
        self.screen_size = tuple(screen_size) if screen_size else self._detect_screen_size()
        self.name = f"adb({self.screen_size[0]}x{self.screen_size[1]})"
        self._lock = threading.Lock()
        self._proc = None
        self._q = queue.Queue()
        self._seq = 0
        atexit.register(self.close)

    def _detect_screen_size(self):
        w = h = None
        try:
            r = subprocess.run([self.adb, "-s", self.serial, "shell", "wm", "size"],
                               capture_output=True, text=True, timeout=6, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            if r.returncode == 0:
                override = re.search(r"Override size:\s*(\d+)x(\d+)", r.stdout)
                physical = re.search(r"Physical size:\s*(\d+)x(\d+)", r.stdout)
                m = override or physical
                if m:
                    w, h = int(m.group(1)), int(m.group(2))
        except Exception:
            pass
        if w is None or h is None or w > h:
            try:
                raw = subprocess.run([self.adb, "-s", self.serial, "exec-out", "screencap"],
                                     capture_output=True, timeout=10, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
                if len(raw) >= 8:
                    sw, sh = struct.unpack_from("<II", raw, 0)
                    if 200 <= sw <= 4096 and 200 <= sh <= 4096:
                        w, h = sw, sh
            except Exception:
                pass
        return (w, h) if (w and h) else DEFAULT_SCREEN

    def to_pixels(self, fx, fy):
        w, h = self.screen_size
        return max(0, min(w - 1, round(fx * w))), max(0, min(h - 1, round(fy * h)))

    def _ensure_shell(self):
        if self._proc is not None and self._proc.poll() is None:
            return
        self._close_shell()
        self._q = queue.Queue()
        self._proc = subprocess.Popen(
            [self.adb, "-s", self.serial, "shell"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        proc, q = self._proc, self._q

        def reader():
            try:
                for line in proc.stdout:
                    q.put(line.strip())
            except Exception:
                pass
            finally:
                q.put(None)

        threading.Thread(target=reader, daemon=True).start()

    def _close_shell(self):
        proc = self._proc
        self._proc = None
        if proc is not None:
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def _run_shell(self, cmd, timeout=5.0):
        with self._lock:
            self._seq += 1
            marker = f"__CR_DONE_{self._seq}__"
            try:
                self._ensure_shell()
                self._proc.stdin.write(f"{cmd}; echo {marker}\n")
                self._proc.stdin.flush()
                deadline = time.monotonic() + timeout
                while True:
                    left = deadline - time.monotonic()
                    if left <= 0:
                        raise TimeoutError("adb shell gesture timed out")
                    line = self._q.get(timeout=left)
                    if line is None:
                        raise ConnectionError("adb shell closed unexpectedly")
                    if marker in line:
                        return
            except Exception:
                self._close_shell()
                subprocess.run([self.adb, "-s", self.serial, "shell", cmd],
                               capture_output=True, timeout=timeout, check=True, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    def place(self, cfx, cfy, tfx, tfy):
        x1, y1 = self.to_pixels(cfx, cfy)
        x2, y2 = self.to_pixels(tfx, tfy)
        if self.method == "click":
            gap = (self.tap_gap_ms + random.uniform(0, self.tap_gap_jitter_ms)) / 1000.0
            cmd = f"input tap {x1} {y1}; sleep {gap:.3f}; input tap {x2} {y2}"
        else:
            cmd = f"input swipe {x1} {y1} {x2} {y2} {self.drag_ms}"
        self._run_shell(cmd)
        return f"adb/{self.method} ({x1},{y1})->({x2},{y2})"

    def press(self, fx, fy):
        x, y = self.to_pixels(fx, fy)
        self._run_shell(f"input tap {x} {y}")
        return f"adb/tap ({x},{y})"

    def close(self):
        self._close_shell()


class _MOUSEINPUT(ctypes.Structure):
    _fields_ = [
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    ]


class _INPUT_UNION(ctypes.Union):
    _fields_ = [("mi", _MOUSEINPUT)]


class _INPUT(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("union", _INPUT_UNION)]


class MouseInput:

    INPUT_MOUSE = 0
    MOUSEEVENTF_MOVE = 0x0001
    MOUSEEVENTF_LEFTDOWN = 0x0002
    MOUSEEVENTF_LEFTUP = 0x0004
    MOUSEEVENTF_ABSOLUTE = 0x8000
    MOUSEEVENTF_VIRTUALDESK = 0x4000

    def __init__(self, method="click", drag_ms=180, tap_gap_ms=110, tap_gap_jitter_ms=0):
        self.method = normalize_method(method)
        self.drag_ms = max(60, int(drag_ms))
        self.tap_gap_ms = max(5, int(tap_gap_ms))
        self.tap_gap_jitter_ms = max(0, int(tap_gap_jitter_ms))
        self.name = "mouse"
        self._user32 = ctypes.windll.user32

    def _send(self, x, y, flags):
        vx = self._user32.GetSystemMetrics(76)
        vy = self._user32.GetSystemMetrics(77)
        vw = max(1, self._user32.GetSystemMetrics(78))
        vh = max(1, self._user32.GetSystemMetrics(79))
        ax = int(round((x - vx) * 65535 / max(1, vw - 1)))
        ay = int(round((y - vy) * 65535 / max(1, vh - 1)))
        inp = _INPUT(
            type=self.INPUT_MOUSE,
            union=_INPUT_UNION(mi=_MOUSEINPUT(
                dx=ax, dy=ay, mouseData=0,
                dwFlags=flags | self.MOUSEEVENTF_MOVE | self.MOUSEEVENTF_ABSOLUTE | self.MOUSEEVENTF_VIRTUALDESK,
                time=0, dwExtraInfo=0,
            )),
        )
        self._user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(_INPUT))

    MOVE_S = 0.008
    HOLD_S = 0.022

    def _click_at(self, x, y):
        self._send(x, y, 0)
        time.sleep(self.MOVE_S)
        self._send(x, y, self.MOUSEEVENTF_LEFTDOWN)
        time.sleep(self.HOLD_S)
        self._send(x, y, self.MOUSEEVENTF_LEFTUP)

    def place(self, cfx, cfy, tfx, tfy):
        rect = overlay.render_rect()
        if not rect:
            raise RuntimeError("emulator RenderWindow not visible")
        l, t, r, b = rect
        w, h = r - l, b - t
        x1, y1 = round(l + cfx * w), round(t + cfy * h)
        x2, y2 = round(l + tfx * w), round(t + tfy * h)
        if self.method == "click":
            self._click_at(x1, y1)
            time.sleep((self.tap_gap_ms + random.uniform(0, self.tap_gap_jitter_ms)) / 1000.0)
            self._click_at(x2, y2)
        else:
            steps = 12
            self._send(x1, y1, 0)
            time.sleep(0.020)
            self._send(x1, y1, self.MOUSEEVENTF_LEFTDOWN)
            time.sleep(0.035)
            dt = max(0.005, (self.drag_ms / 1000.0) / steps)
            for i in range(1, steps + 1):
                frac = i / steps
                self._send(round(x1 + (x2 - x1) * frac), round(y1 + (y2 - y1) * frac), 0)
                time.sleep(dt)
            time.sleep(0.025)
            self._send(x2, y2, self.MOUSEEVENTF_LEFTUP)
        return f"mouse/{self.method} ({x1},{y1})->({x2},{y2})"

    def press(self, fx, fy):
        rect = overlay.render_rect()
        if not rect:
            raise RuntimeError("emulator RenderWindow not visible")
        l, t, r, b = rect
        x, y = round(l + fx * (r - l)), round(t + fy * (b - t))
        self._click_at(x, y)
        return f"mouse/click ({x},{y})"

    def close(self):
        pass


class AutoPlacer:

    def __init__(self, src, layout, mapping, backend, *, dry_run=False, paused=False,
                 min_score=0.0, max_age_s=6.0, cooldown_s=2.5, settle_s=0.35, lead_ms=150,
                 enable_hotkey=True, on_log=None):
        self.src = src
        self.layout = layout
        self.mapping = mapping
        self.backend = backend
        self.dry_run = bool(dry_run)
        self.paused = bool(paused)
        self.min_score = float(min_score)
        self.max_age_s = float(max_age_s)
        self.cooldown_s = float(cooldown_s)
        self.settle_s = float(settle_s)
        self.lead_ms = int(lead_ms)
        self.enable_hotkey = bool(enable_hotkey)
        self.on_log = on_log or (lambda msg: print(msg, flush=True))

        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._hotkey_prev = False
        self.auto_rematch, self.rematch_delay_s = False, 5.0
        self.rematch_spot = None
        try:
            self.rematch_spot = json.loads(REMATCH_FILE.read_text(encoding="utf-8")).get("spot")
        except Exception:
            pass
        self._rm = {"ms": None, "adv": 0.0, "seen": False, "end": None}
        self.rematch_patch, self.rematch_steps = None, []
        self._rec, self._rm_busy, self._rm_stop = None, False, threading.Event()
        self.idle_taps_per_min, self.emotes_per_min = 0.0, 0.0
        self.emote = {"button": None, "emotes": []}
        self.emote_gl = self.emote_gg = False
        self.arm_vk, self.arm_key = VK_F8, "F8"
        self.tap_burst_max = 3
        self.tap_gap_min_ms, self.tap_gap_max_ms = 70, 160
        self.emote_quiet_losing = True
        self._gl_sent = False
        self.reload_spots()
        self._next_tap = self._next_emote = None
        self._sel_slot = None

        self._last_clock_ms = None
        self._last_clock_wall = 0.0
        self._clock_ticks = 0
        self._pending = None
        self._timing = None
        self._card_placed = {}
        self._executed = set()
        self._placements = 0
        self._last_action = None
        self._state_label = "PAUSED" if self.paused else ("DRY-RUN" if self.dry_run else "ACTIVE")
        self._detail = f"press {self.arm_key} to arm" if self.paused else "waiting for battle..."

    def configure(self, **kw):
        old_backend = None
        with self._lock:
            if "layout" in kw and kw["layout"] is not None:
                self.layout = kw["layout"]
            if "mapping" in kw and kw["mapping"] is not None:
                self.mapping = kw["mapping"]
            if "backend" in kw and kw["backend"] is not None and kw["backend"] is not self.backend:
                old_backend = self.backend
                self.backend = kw["backend"]
            if "dry_run" in kw:
                self.dry_run = bool(kw["dry_run"])
            if "paused" in kw:
                self.paused = bool(kw["paused"])
            if "min_score" in kw:
                self.min_score = float(kw["min_score"])
            if "max_age_s" in kw:
                self.max_age_s = float(kw["max_age_s"])
            if "cooldown_s" in kw:
                self.cooldown_s = max(0.3, float(kw["cooldown_s"]))
            if "auto_rematch" in kw:
                self.auto_rematch = bool(kw["auto_rematch"])
            if "rematch_delay_s" in kw:
                self.rematch_delay_s = max(1.0, float(kw["rematch_delay_s"]))
            if "settle_s" in kw:
                self.settle_s = max(0.05, float(kw["settle_s"]))
            if "lead_ms" in kw:
                self.lead_ms = int(kw["lead_ms"])
            if "arm_vk" in kw:
                vk = int(kw["arm_vk"])
                if 8 <= vk <= 0xFE and vk != VK_F9:
                    self.arm_vk = vk
                    self._hotkey_prev = True
            if "arm_key" in kw:
                self.arm_key = str(kw["arm_key"])[:16] or "F8"
                if self.paused and (self._detail.startswith("press ") or self._detail.startswith("paused (")):
                    self._detail = (f"press {self.arm_key} to arm" if self._detail.startswith("press ") else f"paused ({self.arm_key} to resume)")
            if "tap_burst_max" in kw:
                self.tap_burst_max = min(5, max(1, int(kw["tap_burst_max"])))
            if "tap_gap_min_ms" in kw:
                self.tap_gap_min_ms = min(1000, max(20, int(kw["tap_gap_min_ms"])))
            if "tap_gap_max_ms" in kw:
                self.tap_gap_max_ms = min(1000, max(20, int(kw["tap_gap_max_ms"])))
            if "idle_taps_per_min" in kw:
                self.idle_taps_per_min = max(0.0, float(kw["idle_taps_per_min"])); self._next_tap = None
            for k in ("emote_gl", "emote_gg", "emote_quiet_losing"):
                if k in kw:
                    setattr(self, k, bool(kw[k]))
            if "emotes_per_min" in kw:
                self.emotes_per_min = max(0.0, float(kw["emotes_per_min"])); self._next_emote = None
            if self.paused:
                self._state_label = "PAUSED"
            elif self.dry_run:
                self._state_label = "DRY-RUN"
            elif self._state_label in ("PAUSED", "DRY-RUN"):
                self._state_label = "ACTIVE"
        if old_backend is not None:
            try:
                old_backend.close()
            except Exception:
                pass

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=1.5)
        try:
            self.backend.close()
        except Exception:
            pass

    def set_paused(self, paused):
        with self._lock:
            if self.paused == bool(paused):
                return
            self.paused = bool(paused)
            if self.paused:
                self._state_label = "PAUSED"
                self._detail = f"paused ({self.arm_key} to resume)"
            else:
                self._state_label = "DRY-RUN" if self.dry_run else "ACTIVE"
                self._detail = "armed"
            state = "PAUSED" if self.paused else ("DRY-RUN" if self.dry_run else "ARMED")
        self.on_log(f"[auto] {state}")

    def toggle_pause(self):
        with self._lock:
            target = not self.paused
        self.set_paused(target)

    def get_status(self):
        with self._lock:
            return {
                "enabled": not self.paused,
                "dry_run": self.dry_run,
                "state": self._state_label,
                "detail": self._detail,
                "placements": self._placements,
                "last_action": dict(self._last_action) if self._last_action else None,
            }

    def _set_status(self, state, detail):
        with self._lock:
            self._state_label = state
            self._detail = detail
        kind = (state, " ".join(str(detail).split()[:2]))
        now = time.monotonic()
        if state not in ("PLACING", "PAUSED") and (kind != getattr(self, "_logged_kind", None)
                                                    or now - getattr(self, "_logged_at", 0) > 10):
            self._logged_kind, self._logged_at = kind, now
            try:
                self.on_log(f"[status] {state}: {detail}")
            except Exception:
                pass

    def _poll_hotkey(self):
        if not self.enable_hotkey:
            return
        try:
            down = bool(ctypes.windll.user32.GetAsyncKeyState(self.arm_vk) & 0x8000)
        except Exception:
            return
        if down and not self._hotkey_prev:
            self.toggle_pause()
        self._hotkey_prev = down
        try:
            mark = bool(ctypes.windll.user32.GetAsyncKeyState(VK_F9) & 0x8000)
        except Exception:
            return
        if mark and not getattr(self, "_mark_prev", False):
            self.mark_ability_spot()
        self._mark_prev = mark

    def mark_ability_spot(self, only=False):
        try:
            rect = overlay.render_rect()
            if not rect:
                raise RuntimeError("emulator window not visible")
            pt = wintypes.POINT()
            ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
            l, t, r, b = rect
            fx, fy = (pt.x - l) / max(1, r - l), (pt.y - t) / max(1, b - t)
            if not (0.0 <= fx <= 1.0 and 0.0 <= fy <= 1.0):
                raise RuntimeError("the pointer is not over the game")
            with self._lock:
                spots = list(self.layout.get("abilities") or [])
                if len(spots) >= 3 or only:
                    spots = []
                spots.append([round(fx, 4), round(fy, 4)])
                self.layout["abilities"] = spots
                layout = self.layout
            layouts = overlay.load_layouts()
            name = next((n for n, v in layouts.items() if v.get("cards") == layout.get("cards")
                         and v.get("arena") == layout.get("arena")), None)
            if name is None:
                raise RuntimeError("this layout is not in overlay_layouts.json")
            layouts[name]["abilities"] = spots
            overlay.LAYOUTS.write_text(json.dumps(layouts, indent=1))
            self.on_log(f"[auto] ability button {len(spots)} marked at ({fx:.3f}, {fy:.3f}) in layout '{name}'")
        except Exception as e:
            self.on_log(f"[auto] could not mark the ability button: {e}")

    def _adb(self):
        return getattr(self.backend, "adb", None) or crscan.ADB, getattr(self.backend, "serial", None) or crscan.SERIAL

    def _pointer_spot(self):
        rect = overlay.render_rect()
        if not rect:
            return None
        pt = wintypes.POINT()
        ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
        l, t, r, b = rect
        fx, fy = (pt.x - l) / max(1, r - l), (pt.y - t) / max(1, b - t)
        return (fx, fy) if 0.0 <= fx <= 1.0 and 0.0 <= fy <= 1.0 else None

    def mark_rematch_spot(self):
        try:
            if not overlay.render_rect():
                raise RuntimeError("emulator window not visible")
            spot = self._pointer_spot()
            if spot is None:
                raise RuntimeError("the pointer is not over the game")
            fx, fy = spot
            self.rematch_spot = [round(fx, 4), round(fy, 4)]
            data = {"spot": self.rematch_spot}
            img = vision.grab(*self._adb())
            if img is not None:
                data["patch"] = vision.pack(vision.cut(img, fx, fy))
            self.rematch_patch = vision.unpack(data.get("patch"))
            REMATCH_FILE.write_text(json.dumps(data), encoding="utf-8")
            self.on_log(f"[rematch] button marked at ({fx:.3f}, {fy:.3f})"
                        + (" with its picture" if img is not None else " (no screenshot over adb: it will be clicked without looking)"))
        except Exception as e:
            self.on_log(f"[rematch] could not mark the button: {e}")

    def start_recording(self):
        if self._rec:
            return
        rec = {"stop": threading.Event(), "steps": [], "frames": [], "last": time.monotonic(), "size": None}
        self._rec = rec
        threading.Thread(target=self._record_frames, args=(rec,), daemon=True).start()
        threading.Thread(target=self._record_clicks, args=(rec,), daemon=True).start()
        self.on_log("[rematch] recording: from the end screen, click OK and everything up to sending the battle, "
                    "about a second apart, then press Stop recording")

    def stop_recording(self, why=""):
        rec = self._rec
        if not rec:
            return
        self._rec = None
        rec["stop"].set()
        steps = rec["steps"]
        if not steps:
            self.on_log("[rematch] recording stopped" + (f" ({why})" if why else "") + ": no clicks, the old steps are kept")
            return
        data = {"size": rec["size"], "steps": [{"spot": s["spot"], "patch": vision.pack(s["cells"])} for s in steps]}
        REMATCH_STEPS_FILE.write_text(json.dumps(data), encoding="utf-8")
        self.rematch_steps = [{"spot": d["spot"], "cells": vision.unpack(d["patch"])} for d in data["steps"]]
        self.on_log(f"[rematch] recording stopped{f' ({why})' if why else ''}: {len(steps)} step{'s' if len(steps) != 1 else ''} saved")

    def _record_frames(self, rec):
        adb = self._adb()
        while not rec["stop"].is_set():
            t = time.monotonic()
            img = vision.grab(*adb)
            if img is None:
                time.sleep(0.5)
                continue
            rec["size"] = [int(img.shape[1]), int(img.shape[0])]
            rec["frames"] = (rec["frames"] + [(t, img)])[-8:]

    def _record_clicks(self, rec):
        user32 = ctypes.windll.user32
        prev = bool(user32.GetAsyncKeyState(0x01) & 0x8000)
        while not rec["stop"].is_set():
            down = bool(user32.GetAsyncKeyState(0x01) & 0x8000)
            if down and not prev:
                t = time.monotonic()
                spot = self._pointer_spot()
                if spot:
                    after = rec["steps"][-1]["t"] + 0.3 if rec["steps"] else 0.0
                    frame = next((img for ft, img in reversed(rec["frames"]) if after <= ft < t - 0.05), None)
                    if frame is None:
                        n = len(rec["steps"]) + 1
                        rec["steps"] = []
                        self.stop_recording()
                        self.on_log(f"[rematch] step {n} came before a screenshot of that screen was ready (wait about a "
                                    "second between clicks): nothing saved, record again")
                        return
                    rec["steps"].append({"spot": [round(spot[0], 4), round(spot[1], 4)], "cells": vision.cut(frame, *spot), "t": t})
                    rec["last"] = t
                    self.on_log(f"[rematch] step {len(rec['steps'])} recorded at ({spot[0]:.3f}, {spot[1]:.3f})")
            prev = down
            if time.monotonic() - rec["last"] > 120:
                self.stop_recording("2 minutes without a click")
                return
            time.sleep(0.015)

    def reload_spots(self):
        emo = {"button": None, "emotes": [], "good_luck": None, "good_game": None}
        try:
            emo.update(json.loads(EMOTE_FILE.read_text(encoding="utf-8")))
        except Exception:
            pass
        self.emote = emo
        try:
            data = json.loads(REMATCH_FILE.read_text(encoding="utf-8"))
            self.rematch_spot = data.get("spot")
            self.rematch_patch = vision.unpack(data.get("patch")) if data.get("spot") else None
        except Exception:
            pass
        try:
            steps = json.loads(REMATCH_STEPS_FILE.read_text(encoding="utf-8")).get("steps") or []
            self.rematch_steps = [{"spot": s["spot"], "cells": vision.unpack(s["patch"])} for s in steps
                                  if s.get("spot") and vision.unpack(s.get("patch")) is not None]
        except Exception:
            pass

    def _send_emote(self, spot, backend, what, ms=None):
        btn = self.emote.get("button")
        if not btn or not spot:
            return False
        try:
            backend.press(clamp01(btn[0]), clamp01(btn[1]))
            time.sleep(random.uniform(0.35, 0.7))
            backend.press(clamp01(spot[0]), clamp01(spot[1]))
            self.on_log((f"[{ms / 1000:6.1f}s] " if ms is not None else "[emote] ") + f"EMOTE    {what}")
            return True
        except Exception as e:
            self.on_log(f"[emote] click failed: {e}")
            return False

    @staticmethod
    def _behind(st):
        tw = {0: [], 1: []}
        for u in st.get("units") or []:
            if u.get("kind") in ("king_tower", "princess_tower") and u.get("team") in tw and (u.get("hp") or 0) > 0:
                tw[u["team"]].append(u["hp"])
        if len(tw[1]) != len(tw[0]):
            return len(tw[1]) < len(tw[0])
        return sum(tw[1]) < 0.85 * sum(tw[0])

    def mark_emote_spot(self, which):
        try:
            if which == "clear":
                self.emote = {"button": None, "emotes": []}
            else:
                rect = overlay.render_rect()
                if not rect:
                    raise RuntimeError("emulator window not visible")
                pt = wintypes.POINT()
                ctypes.windll.user32.GetCursorPos(ctypes.byref(pt))
                l, t, r, b = rect
                fx, fy = (pt.x - l) / max(1, r - l), (pt.y - t) / max(1, b - t)
                if not (0.0 <= fx <= 1.0 and 0.0 <= fy <= 1.0):
                    raise RuntimeError("the pointer is not over the game")
                spot = [round(fx, 4), round(fy, 4)]
                if which == "button":
                    self.emote["button"] = spot
                else:
                    self.emote["emotes"] = (self.emote.get("emotes") or [])[-7:] + [spot]
            EMOTE_FILE.write_text(json.dumps(self.emote), encoding="utf-8")
            self.on_log(f"[emote] {'cleared' if which == 'clear' else which + ' marked'}: button "
                        f"{'marked' if self.emote.get('button') else 'not marked'}, {len(self.emote.get('emotes') or [])} emote(s)")
        except Exception as e:
            self.on_log(f"[emote] could not mark: {e}")

    def _idle_step(self, now, ms, layout, backend, dry_run):
        if dry_run:
            return
        if self.emote_gl and not self._gl_sent:
            self._gl_sent = True
            if ms < 12000 and self._sel_slot is None and self._send_emote(self.emote.get("good_luck"), backend, "good luck", ms):
                return
        if self.emotes_per_min > 0 and self.emote.get("button") and self.emote.get("emotes"):
            if self._next_emote is None:
                self._next_emote = now + random.expovariate(self.emotes_per_min / 60.0)
            elif now >= self._next_emote and self._sel_slot is None:
                self._next_emote = now + max(4.0, random.expovariate(self.emotes_per_min / 60.0))
                if self.emote_quiet_losing and self._behind(self.src.state or {}):
                    return
                n = random.randrange(len(self.emote["emotes"]))
                self._send_emote(self.emote["emotes"][n], backend, f"emote {n + 1}", ms)
                return
        if self.idle_taps_per_min > 0:
            cards = layout.get("cards") or []
            if len(cards) < 4:
                return
            if self._next_tap is None:
                self._next_tap = now + random.expovariate(self.idle_taps_per_min / 60.0)
            elif now >= self._next_tap:
                self._next_tap = now + max(0.6, random.expovariate(self.idle_taps_per_min / 60.0))
                slot, seq = random.randrange(4), []
                try:
                    most = self.tap_burst_max
                    lo, hi = sorted((self.tap_gap_min_ms, self.tap_gap_max_ms))
                    for i in range(random.choices(range(1, most + 1), weights=range(most, 0, -1))[0]):
                        if i:
                            slot = random.choice([s for s in range(4) if s != slot])
                            time.sleep(random.uniform(lo, hi) / 1000.0)
                        backend.press(clamp01(cards[slot][0]), clamp01(cards[slot][1]))
                        seq.append(slot + 1)
                        self._sel_slot = slot
                    self.on_log(f"[{ms / 1000:6.1f}s] TAP      slot {' '.join(map(str, seq))} (idle, nothing played)")
                except Exception as e:
                    self.on_log(f"[idle] tap failed: {e}")

    def _rematch_step(self, st, now, paused, dry_run, backend):
        rm = self._rm
        ms = st.get("battle_ms") if st and not st.get("problems") and len(st.get("players", {})) == 2 else None
        if ms is not None and (rm["ms"] is None or ms != rm["ms"]):
            if rm["ms"] is not None and ms > rm["ms"]:
                rm["adv"] = now
            rm["ms"] = ms
        running = ms is not None and now - rm["adv"] < 1.0 and self._kings_alive(st)
        if running:
            rm["end"] = None
            if ms < 10000:
                rm["clicked"] = False
                self._rm_stop.set()
                if self._rec:
                    self.stop_recording("a battle started")
            elif not rm.get("clicked"):
                rm["seen"] = True
            return
        if not rm["seen"]:
            invite = rm.get("how") == "steps"
            wait, limit = (INVITE_RETRY_S, INVITE_RETRIES) if invite else (REMATCH_RETRY_S, REMATCH_RETRIES)
            if (rm.get("clicked") and self.auto_rematch and not paused and not dry_run and not self._rm_busy
                    and (self.rematch_spot or self.rematch_steps) and rm.get("tries", 0) < limit
                    and now - rm.get("click_t", now) >= wait):
                rm["tries"] = rm.get("tries", 0) + 1
                rm["click_t"] = now
                self._rematch_go(backend, f"no new battle yet ({rm['tries']}/{limit})")
                if rm["tries"] == limit:
                    self.on_log("[rematch] last retry: giving up after it until the next battle")
            return
        if rm["end"] is None:
            rm["end"] = now
            if self.emote_gg and not paused and not dry_run:
                self._send_emote(self.emote.get("good_game"), backend, "good game")
        if now - rm["end"] < self.rematch_delay_s:
            return
        rm["seen"], rm["end"] = False, None
        if not self.auto_rematch or paused or dry_run:
            return
        if not self.rematch_spot and not self.rematch_steps:
            self.on_log("[rematch] battle over, but neither the rematch button nor the steps are set up yet")
            return
        rm["click_t"], rm["tries"], rm["clicked"], rm["how"] = now, 0, True, None
        self._rematch_go(backend, "battle over")

    def _rematch_go(self, backend, why):
        if self._rm_busy:
            return
        self._rm_busy = True
        self._rm_stop.clear()
        threading.Thread(target=self._rematch_run, args=(backend, why), daemon=True).start()

    def _rematch_click(self, backend, spot):
        return backend.press(clamp01(spot[0]), clamp01(spot[1]))

    def _rematch_run(self, backend, why):
        rm = self._rm
        try:
            spot, patch, steps = self.rematch_spot, self.rematch_patch, list(self.rematch_steps)
            if patch is None and not steps:
                rm["how"] = "blind"
                self.on_log(f"[rematch] {why}, clicked rematch | {self._rematch_click(backend, spot)}")
                return
            img = vision.grab(*self._adb())
            if img is None:
                if spot:
                    rm["how"] = "blind"
                    self.on_log(f"[rematch] {why}: no screenshot over adb, clicked the rematch spot without looking | "
                                f"{self._rematch_click(backend, spot)}")
                else:
                    self.on_log(f"[rematch] {why}: no screenshot over adb, nothing clicked")
                return
            s_r = vision.score(img, spot, patch) if spot and patch is not None else None
            if s_r is not None and s_r >= vision.SEEN:
                rm["how"] = "rematch"
                self.on_log(f"[rematch] {why}: rematch button on screen ({s_r:.2f}), clicked | {self._rematch_click(backend, spot)}")
                return
            s_0 = vision.score(img, steps[0]["spot"], steps[0]["cells"]) if steps else None
            if s_0 is not None and s_0 >= vision.SEEN:
                rm["how"] = "steps"
                self._run_steps(backend, steps, img, why, s_0)
                return
            if spot and patch is None:
                rm["how"] = "blind"
                self.on_log(f"[rematch] {why}: first step not on screen ({s_0:.2f}), clicked the rematch spot | "
                            f"{self._rematch_click(backend, spot)}")
                return
            f = lambda s: "not set up" if s is None else f"{s:.2f}"
            self.on_log(f"[rematch] {why}: neither the rematch button ({f(s_r)}) nor step 1 ({f(s_0)}) is on screen, nothing clicked")
        except Exception as e:
            self.on_log(f"[rematch] {why}: failed: {e}")
        finally:
            self._rm_busy = False

    def _run_steps(self, backend, steps, img, why, first):
        n = len(steps)
        self.on_log(f"[rematch] {why}: step 1 of {n} on screen ({first:.2f}), playing the recorded steps")
        adb = self._adb()
        for i, step in enumerate(steps):
            deadline, best = time.monotonic() + STEP_WAIT_S, -1.0
            while True:
                if self._rm_stop.is_set() or not self.auto_rematch or self.paused or self.dry_run:
                    self.on_log(f"[rematch] steps stopped before step {i + 1} of {n}")
                    return
                if img is None:
                    img = vision.grab(*adb)
                sc = vision.score(img, step["spot"], step["cells"]) if img is not None else -1.0
                img = None
                best = max(best, sc)
                if sc >= vision.SEEN:
                    how = self._rematch_click(backend, step["spot"])
                    self.on_log(f"[rematch] step {i + 1} of {n} on screen ({sc:.2f}), clicked | {how}")
                    time.sleep(0.8)
                    break
                if time.monotonic() > deadline:
                    self.on_log(f"[rematch] step {i + 1} of {n} did not show within {STEP_WAIT_S:.0f} s (best {best:.2f}): stopped there")
                    return
                time.sleep(0.3)
        self.on_log("[rematch] all steps clicked, waiting for the battle")

    def _reset_match(self):
        self._pending = None
        self._card_placed.clear()
        self._executed.clear()
        self._clock_ticks = 0
        self._placements = 0
        self._sel_slot = None; self._next_tap = self._next_emote = None; self._gl_sent = False

    def _loop(self):
        while not self._stop.is_set():
            self._poll_hotkey()
            try:
                self.tick_once()
            except Exception as e:
                self._set_status("ERROR", str(e)[:60])
                self.on_log(f"[auto] error: {e}")
                time.sleep(0.5)
            self._stop.wait(0.04)

    def _timing_step(self, st, hand, elixir, played):
        t = self._timing
        if t is None:
            return
        el, seen = time.monotonic() - t["t0"], t["seen"]
        if "hand" not in seen and (t["slot"] >= len(hand) or hand[t["slot"]] != t["card"]):
            seen["hand"] = el
        if "elixir" not in seen and t["cost"] is not None and elixir <= t["elixir"] - max(0.5, t["cost"] - 0.7):
            seen["elixir"] = el
        if "counted" not in seen and played > t["played"]:
            seen["counted"] = el
        if "board" not in seen:
            new = [u for u in st.get("units") or [] if u.get("team") == 1 and u.get("id") not in t["ids"]
                   and u.get("name") == t["card"]]
            if new:
                seen["board"] = el
                seen["board_made"] = el - min(u.get("age_ms") or 0 for u in new) / 1000.0
        if len(seen) < 5 and el < 4.0:
            return
        self._timing = None
        if not paths.LOGS_ON:
            return
        f = lambda k: f"+{seen[k]:.2f}s" if k in seen else "-"
        self.on_log(f"[timing] {t['card']}: click took {t['click']:.2f}s | left hand {f('hand')} | elixir paid {f('elixir')} | "
                    f"counted {f('counted')} | on board {f('board_made')}")
        try:
            with open(PLAY_LOG.parent / "timing.jsonl", "a", encoding="utf-8") as fh:
                fh.write(json.dumps({"wall": time.strftime("%Y-%m-%d %H:%M:%S"), "ms": t["ms"], "card": t["card"],
                                     "click": round(t["click"], 3), **{k: round(v, 3) for k, v in seen.items()}}) + chr(10))
        except Exception:
            pass

    def _kings_alive(self, st):
        kings = {u["team"]: u for u in st.get("units", []) if u.get("kind") == "king_tower"}
        if 0 not in kings or 1 not in kings:
            return False
        for k in kings.values():
            if k.get("hp") is not None and k["hp"] <= 0:
                return False
        return True

    def tick_once(self, now=None):
        now = time.monotonic() if now is None else now
        with self._lock:
            paused = self.paused
            dry_run = self.dry_run
            min_score = self.min_score
            max_age_s = self.max_age_s
            cooldown_s = max(self.cooldown_s, LAND_WAIT_S)
            settle_s = self.settle_s
            lead_ms = self.lead_ms
            layout = self.layout
            mapping = self.mapping
            backend = self.backend

        st = self.src.state
        self._rematch_step(st, now, paused, dry_run, backend)
        if st is None or st.get("problems") or len(st.get("players", {})) != 2:
            if st is None and self._last_clock_ms is not None:
                self._reset_match()
                self._last_clock_ms = None
            if not paused:
                self._set_status("DRY-RUN" if dry_run else "WAITING", "waiting for battle...")
            return None

        ms = st.get("battle_ms")
        if ms is None:
            return None

        if self._last_clock_ms is not None and ms < self._last_clock_ms - 1000:
            self._reset_match()
            self._last_clock_ms = ms
            self._last_clock_wall = now
            self._clock_ticks = 1
            self.on_log("[auto] new battle detected, reset state")
            return None

        if self._last_clock_ms is None or ms > self._last_clock_ms:
            self._last_clock_ms = ms
            self._last_clock_wall = now
            self._clock_ticks += 1

        if paused:
            self._set_status("PAUSED", f"{self.arm_key} to resume")
            return None

        mode_tag = "DRY-RUN" if dry_run else "ACTIVE"

        if not self._kings_alive(st):
            self._pending = None
            self._set_status("WAITING", "match ended (king down)")
            return None
        if ms < 1000:
            self._set_status("WAITING", "battle intro...")
            return None
        if self._clock_ticks < 2 or (now - self._last_clock_wall) > 1.5:
            self._set_status("WAITING", "battle clock not advancing")
            return None

        if "local_team" in st and st["local_team"] is None:
            self._set_status(mode_tag, "waiting to see which side is ours (first card played)")
            return None

        brain = self.src.brain
        blue_p = st["players"]["1"]
        blue_elixir = float(blue_p.get("elixir", 0.0))
        blue_played = int(blue_p.get("cards_played", 0))
        blue_view = brain.views.get(1) or {}

        live_hand = blue_p.get("hand")
        if live_hand and len(live_hand) == 4:
            hand = list(live_hand)
        elif blue_view.get("read") and len(blue_view.get("hand") or []) == 4:
            hand = list(blue_view["hand"])
        else:
            self._set_status("WAITING", "waiting for HUD hand in memory...")
            return None

        for c in list(self._card_placed):
            if c not in hand:
                del self._card_placed[c]
        self._timing_step(st, hand, blue_elixir, blue_played)

        if self._pending is not None:
            pend = self._pending
            elixir_dropped = (
                pend["cost"] is not None
                and blue_elixir <= pend["elixir"] - max(0.5, pend["cost"] - 0.7)
            )
            confirmed = (
                blue_played > pend["cards_played"]
                or (pend["slot"] < len(hand) and hand[pend["slot"]] != pend["card"])
                or elixir_dropped
            )
            if confirmed and not dry_run:
                if pend["confirmed_at"] is None:
                    pend["confirmed_at"] = now
                    why = (
                        f"played={blue_played}" if blue_played > pend["cards_played"]
                        else "slot changed" if (pend["slot"] < len(hand) and hand[pend["slot"]] != pend["card"])
                        else f"elixir {pend['elixir']:.1f}->{blue_elixir:.1f}"
                    )
                    self.on_log(f"[{ms / 1000:6.1f}s] confirmed {pend['card']} ({why})")
                if now - pend["confirmed_at"] < settle_s:
                    self._set_status("PLACING", f"settling after {pend['card']}...")
                    return None
                self._pending = None
            elif now - pend["wall_t"] >= pend.get("lock_s", cooldown_s):
                if pend.get("lock_s") is not None:
                    pass
                elif not dry_run:
                    self.on_log(f"[{ms / 1000:6.1f}s] note: {pend['card']} not confirmed after {cooldown_s:.1f}s")
                self._pending = None
            else:
                left = max(0.0, pend.get("lock_s", cooldown_s) - (now - pend["wall_t"]))
                self._set_status("PLACING", f"deploying {pend['card']} ({left:.1f}s lock)")
                return None

        adv = brain.advice
        if not adv or adv.get("ms") is None:
            self._set_status(mode_tag, brain.advice_note or "waiting for simulator...")
            self._idle_step(now, ms, layout, backend, dry_run)
            return None
        age_ms = ms - adv["ms"]
        effective_max_s = min(9.0, max(max_age_s, float(adv.get("took") or 0.0) + 1.5))
        if age_ms < 0 or age_ms > int(effective_max_s * 1000):
            self._set_status(mode_tag, f"plan stale ({age_ms / 1000:.1f}s), waiting for sim...")
            return None

        steps = adv.get("plan") or ([adv["best"]] if adv.get("best") else [])
        if not steps:
            if blue_elixir >= 9.5 and now - getattr(self, "_wait_logged", 0) > 5:
                self._wait_logged = now
                try:
                    _log_dir()
                    with open(PLAY_LOG.with_name("waits.jsonl"), "a", encoding="utf-8") as f:
                        f.write(json.dumps({"wall": time.strftime("%Y-%m-%d %H:%M:%S"), "ms": ms, "elixir": blue_elixir,
                                            "hand": hand, "advice": adv, "state": st}, default=str) + chr(10))
                except Exception:
                    pass
            self._set_status(mode_tag, "waiting is best")
            self._idle_step(now, ms, layout, backend, dry_run)
            return None

        remaining = [
            (k, step) for k, step in enumerate(steps)
            if (step["card"] in hand or step.get("ability")) and (adv["ms"], k) not in self._executed
        ]
        if not remaining:
            self._set_status(mode_tag, "plan done, awaiting next sim...")
            self._idle_step(now, ms, layout, backend, dry_run)
            return None

        k, step = remaining[0]
        card = step["card"]
        score = int(adv.get("score") or 0)

        if step.get("ability"):
            if score < min_score:
                self._set_status(mode_tag, f"skipping {card} (score {score:+d} < {min_score:+.0f})")
                return None
            due_ms = adv["ms"] + int(step.get("tick", 0)) * 50
            if ms < due_ms - lead_ms:
                self._set_status(mode_tag, f"next {k + 1} {card} in {(due_ms - ms) / 1000:.1f}s")
                return None
            cost = step.get("cost")
            if cost is not None and blue_elixir + 0.05 < cost:
                self._set_status(mode_tag, f"waiting elixir {blue_elixir:.1f}/{cost} for {card}")
                return None
            self._executed.add((adv["ms"], k))
            spots = layout.get("abilities") or []
            if not spots:
                self._set_status(mode_tag, f"{card}: button not marked (pointer on it, press F9)")
                if now - getattr(self, "_nospot_logged", 0) > 20:
                    self._nospot_logged = now
                    self.on_log(f"[{ms / 1000:6.1f}s] SKIP     {card}: the ability button's place is not marked yet - "
                                f"put the pointer on the button and press F9")
                return None
            fx, fy = spots[min(int(step.get("button", 0)), len(spots) - 1)]
            self._pending = {"card": card, "slot": 99, "cards_played": 10 ** 9, "elixir": blue_elixir,
                             "cost": cost or None, "wall_t": now, "confirmed_at": None, "lock_s": ABILITY_LOCK_S}
            how = "dry-run" if dry_run else backend.press(clamp01(fx), clamp01(fy))
            with self._lock:
                self._placements += 1
                self._state_label = mode_tag
                self._detail = f"{'would press' if dry_run else 'pressed'} {card}"
            self.on_log(f"[{ms / 1000:6.1f}s] {'DRY-PRESS' if dry_run else 'PRESS':8} {card:14} "
                        f"({cost if cost is not None else '?'}e, have {blue_elixir:.1f}e) | {how}")
            try:
                _log_dir()
                with open(PLAY_LOG, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"wall": time.strftime("%Y-%m-%d %H:%M:%S"), "ms": ms, "plan_age_ms": age_ms,
                                        "step": k, "card": card, "ability": True, "x": step.get("x"), "y": step.get("y"),
                                        "score": score, "elixir": blue_elixir, "hand": hand, "dry_run": dry_run,
                                        "advice": adv, "state": st}, default=str) + chr(10))
            except Exception:
                pass
            return {"ms": ms, "card": card, "ability": True, "how": how, "dry_run": dry_run}

        prev = self._card_placed.get(card)
        if prev is not None:
            if not dry_run and (now - prev["wall_t"]) < cooldown_s:
                left = cooldown_s - (now - prev["wall_t"])
                self._set_status("PLACING", f"{card} deploy lock ({left:.1f}s)")
                return None
            if adv["ms"] <= prev["battle_ms"] + 300:
                self._set_status(mode_tag, f"skipping pre-placement plan for {card}")
                return None

        if score < min_score and not (k == 0 and blue_elixir >= 9.7):
            self._set_status(mode_tag, f"skipping {card} (score {score:+d} < {min_score:+.0f})")
            return None

        due_ms = adv["ms"] + int(step.get("tick", 0)) * 50
        if ms < due_ms - lead_ms:
            self._set_status(mode_tag, f"next {k + 1} {card} in {(due_ms - ms) / 1000:.1f}s")
            if due_ms - ms > 1500:
                self._idle_step(now, ms, layout, backend, dry_run)
            return None

        cost = parse_cost(brain.cost.get(card))
        if cost is not None and blue_elixir + 0.05 < cost:
            self._set_status(mode_tag, f"waiting elixir {blue_elixir:.1f}/{cost} for {card}")
            if cost - blue_elixir >= 1.0:
                self._idle_step(now, ms, layout, backend, dry_run)
            return None

        if not adv.get("clone") and not spell_has_target(card, step["x"], step["y"], st.get("units") or []):
            self._executed.add((adv["ms"], k))
            self._set_status(mode_tag, f"skipping {card}: nothing at its aim now")
            self.on_log(f"[{ms / 1000:6.1f}s] SKIP     {card:14} -> tile ({step['x'] / 1000:4.1f},{step['y'] / 1000:4.1f}): "
                        f"nothing of Red's there now (plan from {age_ms / 1000:.1f}s ago)")
            return None

        slot = hand.index(card)
        cards_xy = layout.get("cards") or []
        if slot >= len(cards_xy):
            self._set_status("ERROR", f"layout missing card slot {slot + 1}")
            return None
        cfx, cfy = cards_xy[slot]
        tfx, tfy = mapping(step["x"], step["y"])
        if not (0.0 <= cfx <= 1.0 and 0.0 <= cfy <= 1.0 and -0.05 <= tfx <= 1.05 and -0.05 <= tfy <= 1.05):
            self._set_status("ERROR", f"mapped point out of frame ({tfx:.2f}, {tfy:.2f})")
            return None
        cfx, cfy = clamp01(cfx), clamp01(cfy)
        tfx, tfy = clamp01(tfx), clamp01(tfy)

        self._executed.add((adv["ms"], k))
        if len(self._executed) > 128:
            cutoff = adv["ms"] - 30000
            self._executed = {pair for pair in self._executed if pair[0] >= cutoff}
        self._pending = {
            "card": card,
            "slot": slot,
            "cards_played": blue_played,
            "elixir": blue_elixir,
            "cost": cost,
            "wall_t": now,
            "confirmed_at": None,
        }
        self._card_placed[card] = {"wall_t": now, "battle_ms": ms, "slot": slot}
        self._set_status("PLACING", f"placing {card} (slot {slot + 1})...")

        self._sel_slot = None
        t_click = time.monotonic()
        how = backend.place(cfx, cfy, tfx, tfy)
        if not dry_run:
            self._timing = {"card": card, "slot": slot, "t0": t_click, "click": time.monotonic() - t_click, "ms": ms,
                            "elixir": blue_elixir, "cost": cost, "played": blue_played, "seen": {},
                            "ids": {u.get("id") for u in st.get("units") or []}}
        action = {
            "ms": ms,
            "card": card,
            "slot": slot,
            "step": k,
            "score": score,
            "cost": cost,
            "elixir": blue_elixir,
            "x": step["x"],
            "y": step["y"],
            "cfx": cfx,
            "cfy": cfy,
            "tfx": tfx,
            "tfy": tfy,
            "how": how,
            "dry_run": dry_run,
            "wall_t": time.monotonic(),
        }
        with self._lock:
            self._placements += 1
            self._last_action = action
            self._state_label = mode_tag
            self._detail = f"{'would place' if dry_run else 'placed'} {card} ({step['x']/1000:.1f},{step['y']/1000:.1f})"
        cost_str = f"{cost}e" if cost is not None else "?e"
        tag = "DRY-PLAY" if dry_run else "PLAY"
        self.on_log(
            f"[{ms / 1000:6.1f}s] {tag:8} slot {slot + 1} {card:14} ({cost_str}, have {blue_elixir:.1f}e, "
            f"score {score:+d}) -> tile ({step['x'] / 1000:4.1f},{step['y'] / 1000:4.1f}) | {how}"
        )
        try:
            _log_dir()
            with open(PLAY_LOG, "a", encoding="utf-8") as f:
                f.write(json.dumps({"wall": time.strftime("%Y-%m-%d %H:%M:%S"), "ms": ms, "plan_age_ms": age_ms,
                                    "step": k, "card": card, "x": step["x"], "y": step["y"], "score": score,
                                    "elixir": blue_elixir, "hand": hand, "dry_run": dry_run,
                                    "advice": adv, "state": st}, default=str) + chr(10))
        except Exception:
            pass
        return action


def build_backend(input_mode, method, drag_ms=180, tap_gap_ms=110, screen_arg=None, dry_run=False, tap_gap_jitter_ms=0):
    m = normalize_method(method)
    screen_size = parse_screen_arg(screen_arg) if screen_arg else None
    if dry_run:
        return DryRunInput(screen_size=screen_size or DEFAULT_SCREEN, method=m)
    if input_mode == "mouse":
        return MouseInput(method=m, drag_ms=drag_ms, tap_gap_ms=tap_gap_ms, tap_gap_jitter_ms=tap_gap_jitter_ms)
    return AdbInput(method=m, drag_ms=drag_ms, tap_gap_ms=tap_gap_ms, screen_size=screen_size, tap_gap_jitter_ms=tap_gap_jitter_ms)


def add_auto_args(ap):
    ap.add_argument("--dry-run", action="store_true",
                    help="log and highlight placements without sending input to the emulator")
    ap.add_argument("--paused", action="store_true",
                    help="start paused (press F8 to arm/pause auto-placement)")
    ap.add_argument("--input", dest="input_mode", choices=("mouse", "adb"), default="mouse",
                    help="how to place cards: mouse (default, low-latency Win32 SendInput) or adb")
    ap.add_argument("--method", choices=("click", "tap", "drag"), default="click",
                    help="placement gesture: click/tap (click card then click tile, default) or drag")
    ap.add_argument("--drag-ms", type=int, default=180, help="drag duration in milliseconds (default 180)")
    ap.add_argument("--tap-gap-ms", type=int, default=110,
                    help="pause between card click and tile click in ms (default 110)")
    ap.add_argument("--min-score", type=float, default=0.0,
                    help="minimum simulator advantage over waiting to play (default 0; ignored near 10 elixir)")
    ap.add_argument("--max-age", type=float, default=6.0,
                    help="max age in seconds of a simulator plan to execute (default 6.0)")
    ap.add_argument("--cooldown", type=float, default=2.5,
                    help="deploy-delay lockout in seconds while awaiting play confirmation (default 2.5)")
    ap.add_argument("--settle", type=float, default=0.35,
                    help="seconds to wait after confirmation before chaining the next card (default 0.35)")
    ap.add_argument("--screen", help="override Android screen resolution for adb input, e.g. 900x1600")


def main():
    import viewer
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("layout", nargs="?", help="calibrated layout name in overlay_layouts.json (e.g. training)")
    ap.add_argument("--calibrate", metavar="LAYOUT", help="calibrate 6 towers + 4 hand cards for this layout")
    ap.add_argument("--list", action="store_true", help="list saved layouts")
    ap.add_argument("--no-overlay", action="store_true", help="run headless in the terminal without the overlay window")
    ap.add_argument("--replay", help="(testing) play back a saved dump folder (automatically forces --dry-run)")
    ap.add_argument("--start", type=float, default=0.0, help="--replay: battle second to start from")
    ap.add_argument("--speed", type=float, default=1.0, help="--replay: playback speed")
    ap.add_argument("--duration", type=float, default=0.0, help="(testing) exit automatically after N seconds")
    add_auto_args(ap)
    a = ap.parse_args()

    if a.list:
        for n, lay in overlay.load_layouts().items():
            m = overlay.Mapping(lay["arena"])
            cards = ", ".join(f"({c[0]:.3f},{c[1]:.3f})" for c in lay.get("cards", []))
            print(f"{n:12} fit_err={m.error:.4f}  cards=[{cards}]")
        return
    if a.calibrate:
        return overlay.calibrate(a.calibrate)
    if not a.layout:
        raise SystemExit(__doc__)

    layouts = overlay.load_layouts()
    if a.layout not in layouts:
        saved = f" (saved: {', '.join(layouts)})" if layouts else ""
        raise SystemExit(
            f"no layout '{a.layout}' yet: run  python tools/auto_placer.py --calibrate {a.layout}{saved}"
        )
    layout = layouts[a.layout]
    mapping = overlay.Mapping(layout["arena"])

    dry_run = a.dry_run or bool(a.replay)
    if a.replay and not a.dry_run:
        print("[auto] --replay enabled: forcing --dry-run (no input will be sent)", flush=True)

    overlay.dpi_aware()
    src = viewer.Source(None, use_sim=True, replay=a.replay, speed=a.speed, start_s=a.start)
    backend = build_backend(a.input_mode, a.method, a.drag_ms, a.tap_gap_ms, a.screen, dry_run=dry_run)
    placer = AutoPlacer(
        src, layout, mapping, backend,
        dry_run=dry_run, paused=a.paused, min_score=a.min_score,
        max_age_s=a.max_age, cooldown_s=a.cooldown, settle_s=a.settle,
    )
    placer.start()
    print(
        f"[auto] layout='{a.layout}'  backend={backend.name}  method={normalize_method(a.method)}  "
        f"mode={'DRY-RUN' if dry_run else ('PAUSED' if a.paused else 'ARMED')}  "
        f"(F8 = pause/resume, Ctrl+C = quit)",
        flush=True,
    )

    try:
        if a.no_overlay:
            t0 = time.monotonic()
            last_key = None
            while True:
                if a.duration and (time.monotonic() - t0) >= a.duration:
                    break
                st = placer.get_status()
                norm = re.sub(r"\d+\.\d+s", "Ns", st["detail"])
                key = (st["state"], norm)
                if key != last_key:
                    print(f"[status] {st['state']}: {st['detail']}", flush=True)
                    last_key = key
                time.sleep(0.2)
        else:
            import tkinter as tk
            root = tk.Tk()
            root.withdraw()
            win, cv = overlay.attach(root, src, a.layout, placer=placer)
            print(
                f"[overlay] '{a.layout}' attached; click-through "
                f"{'on' if getattr(win, 'click_through', False) else 'OFF'}",
                flush=True,
            )
            if a.duration:
                root.after(int(a.duration * 1000), root.destroy)

            def poll():
                root.after(200, poll)
            poll()
            root.mainloop()
    except KeyboardInterrupt:
        pass
    finally:
        placer.stop()
        st = placer.get_status()
        print(f"[auto] stopped ({st['placements']} placements)", flush=True)


if __name__ == "__main__":
    main()
