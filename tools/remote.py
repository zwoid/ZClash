import ctypes
import io
import ipaddress
import json
import socket
import struct
import subprocess
import threading
import time
from ctypes import wintypes
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import crscan
import paths

CONF = paths.DATA / "remote.json"
PAGE = Path(__file__).resolve().parent / "remote_page.html"
SET_KEYS = {"auto_rematch", "rematch_limit_h", "rematch_delay_s", "dry_run", "friendly_battle",
            "ahead_troops_s", "ahead_spells_s",
            "method", "tap_gap_ms", "tap_gap_jitter_ms", "drag_ms", "cooldown_s", "settle_s",
            "idle_taps_per_min", "tap_burst_max", "tap_gap_min_ms", "tap_gap_max_ms",
            "emotes_per_min", "emote_gl", "emote_gg", "emote_quiet_losing"}
SHOWN_KEYS = SET_KEYS | {"model", "layout", "decisions_per_s", "input_mode"}
ACTIONS = {"toggle_arm", "set_model", "start_crmem", "toggle_overlay", "toggle_rate"}


def load_conf():
    conf = {"on": False, "port": 8765, "size": 1000, "quality": 66, "fps": 8}
    try:
        conf.update(json.loads(CONF.read_text(encoding="utf-8")))
    except Exception:
        pass
    return conf


def save_conf(conf):
    try:
        CONF.write_text(json.dumps(conf, indent=2), encoding="utf-8")
    except OSError:
        pass


def local_addresses():
    out = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            out.add(info[4][0])
    except OSError:
        pass
    return out


TAILSCALE = ipaddress.ip_network("100.64.0.0/10")


def wanted_addresses(conf):
    return {a for a in local_addresses() if ipaddress.ip_address(a) in TAILSCALE} | {"127.0.0.1"}


def adb_bytes(*args, timeout=15):
    return subprocess.run([crscan.ADB, "-s", crscan.SERIAL, *args], capture_output=True, timeout=timeout,
                          stdin=subprocess.DEVNULL, creationflags=paths.NO_WINDOW).stdout


MODES = {
    "normal": (1000, 66, 8.0),
}


PICTURE_LIMITS = {"size": (480, 4096), "quality": (30, 90), "fps": (1, 30)}


def apply_picture(conf):
    size, quality, fps = (int(min(max(float(conf.get(k, d)), lo), hi)) for k, d, (lo, hi) in
                          (("size", 1000, PICTURE_LIMITS["size"]), ("quality", 66, PICTURE_LIMITS["quality"]),
                           ("fps", 8, PICTURE_LIMITS["fps"])))
    MODES["normal"] = (size, quality, float(fps))


class _BMI(ctypes.Structure):
    _fields_ = [("biSize", wintypes.DWORD), ("biWidth", ctypes.c_long), ("biHeight", ctypes.c_long), ("biPlanes", wintypes.WORD),
                ("biBitCount", wintypes.WORD), ("biCompression", wintypes.DWORD), ("biSizeImage", wintypes.DWORD),
                ("biXPels", ctypes.c_long), ("biYPels", ctypes.c_long), ("biClrUsed", wintypes.DWORD), ("biClrImportant", wintypes.DWORD)]


def _win():
    if not hasattr(_win, "libs"):
        u, g = ctypes.WinDLL("user32", use_last_error=True), ctypes.WinDLL("gdi32", use_last_error=True)
        H, I, B = wintypes.HANDLE, ctypes.c_int, wintypes.BOOL
        u.GetDC.restype, u.GetDC.argtypes = H, [H]
        u.ReleaseDC.restype, u.ReleaseDC.argtypes = I, [H, H]
        u.PrintWindow.restype, u.PrintWindow.argtypes = B, [H, H, wintypes.UINT]
        u.GetClientRect.restype, u.GetClientRect.argtypes = B, [H, ctypes.POINTER(wintypes.RECT)]
        u.IsWindowVisible.restype, u.IsWindowVisible.argtypes = B, [H]
        u.IsIconic.restype, u.IsIconic.argtypes = B, [H]
        u.GetClassNameW.restype, u.GetClassNameW.argtypes = I, [H, wintypes.LPWSTR, I]
        u.GetWindowTextW.restype, u.GetWindowTextW.argtypes = I, [H, wintypes.LPWSTR, I]
        g.CreateCompatibleDC.restype, g.CreateCompatibleDC.argtypes = H, [H]
        g.CreateCompatibleBitmap.restype, g.CreateCompatibleBitmap.argtypes = H, [H, I, I]
        g.SelectObject.restype, g.SelectObject.argtypes = H, [H, H]
        g.DeleteObject.restype, g.DeleteObject.argtypes = B, [H]
        g.DeleteDC.restype, g.DeleteDC.argtypes = B, [H]
        g.GetDIBits.restype, g.GetDIBits.argtypes = I, [H, H, wintypes.UINT, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
        _win.proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
        u.EnumWindows.restype, u.EnumWindows.argtypes = B, [_win.proc, wintypes.LPARAM]
        u.EnumChildWindows.restype, u.EnumChildWindows.argtypes = B, [H, _win.proc, wintypes.LPARAM]
        _win.libs = (u, g)
    return _win.libs


def render_window():
    u, _ = _win()
    found = []

    def child(hwnd, _):
        cls = ctypes.create_unicode_buffer(64)
        u.GetClassNameW(hwnd, cls, 64)
        if cls.value == "RenderWindow" and u.IsWindowVisible(hwnd):
            found.append(hwnd)
        return True

    child_cb = _win.proc(child)

    def top(hwnd, _):
        buf = ctypes.create_unicode_buffer(200)
        u.GetWindowTextW(hwnd, buf, 200)
        if "ldplayer" in buf.value.lower() and u.IsWindowVisible(hwnd) and not u.IsIconic(hwnd):
            u.EnumChildWindows(hwnd, child_cb, 0)
        return True

    u.EnumWindows(_win.proc(top), 0)
    return found[0] if found else None


def window_side():
    hwnd = render_window()
    if not hwnd:
        return None
    u, _ = _win()
    r = wintypes.RECT()
    u.GetClientRect(hwnd, ctypes.byref(r))
    return max(r.right, r.bottom) or None


def grab_window(hwnd):
    from PIL import Image
    u, g = _win()
    r = wintypes.RECT()
    u.GetClientRect(hwnd, ctypes.byref(r))
    w, h = r.right, r.bottom
    if w < 50 or h < 50:
        return None
    hdc = u.GetDC(hwnd)
    if not hdc:
        return None
    mdc = g.CreateCompatibleDC(hdc)
    bmp = g.CreateCompatibleBitmap(hdc, w, h)
    old = g.SelectObject(mdc, bmp) if mdc and bmp else None
    try:
        if not old or not u.PrintWindow(hwnd, mdc, 2):
            return None
        bi = _BMI(ctypes.sizeof(_BMI), w, -h, 1, 32, 0, 0, 0, 0, 0, 0)
        data = ctypes.create_string_buffer(w * h * 4)
        if not g.GetDIBits(mdc, bmp, 0, h, data, ctypes.byref(bi), 0):
            return None
    finally:
        if old:
            g.SelectObject(mdc, old)
        if bmp:
            g.DeleteObject(bmp)
        if mdc:
            g.DeleteDC(mdc)
        u.ReleaseDC(hwnd, hdc)
    im = Image.frombuffer("RGB", (w, h), data, "raw", "BGRX", 0, 1)
    lo_hi = im.resize((32, 32)).convert("L").getextrema()
    return im if lo_hi[1] > 8 else None


class _Skip(Exception):
    pass


class Screen:

    def __init__(self, stop):
        self.stop = stop
        self.cond = threading.Condition()
        self.jpeg, self.seq, self.error, self.source = None, 0, "", ""
        self.portrait = True
        self.mode = "normal"
        self.wanted_at = 0.0
        self.sent = []
        self._wm, self._wm_at = None, 0.0
        self._hwnd, self._window_at, self.misses = None, 0.0, 0
        self.overlay_of = None
        self.want = {False: 0.0, True: 0.0}
        self.out = {False: [None, 0], True: [None, 0]}
        threading.Thread(target=self._loop, daemon=True).start()

    def _adb_image(self):
        from PIL import Image
        raw = adb_bytes("exec-out", "screencap")
        if len(raw) < 16:
            raise RuntimeError("no picture from the emulator (is it running?)")
        w, h = struct.unpack_from("<II", raw, 0)
        body = w * h * 4
        if not 0 < body <= len(raw):
            raise RuntimeError("the emulator sent a picture I cannot read")
        return Image.frombuffer("RGBA", (w, h), raw[len(raw) - body:], "raw", "RGBA", 0, 1).convert("RGB")

    def _grab(self, first=False):
        from PIL import Image
        im, source = None, "window"
        try:
            hwnd = self._hwnd or render_window()
            im = grab_window(hwnd) if hwnd else None
            if im is None and self._hwnd:
                hwnd = render_window()
                im = grab_window(hwnd) if hwnd else None
            self._hwnd = hwnd if im is not None else None
        except Exception:
            im, self._hwnd = None, None
        now = time.monotonic()
        if im is not None:
            self._window_at = now
        elif now - self._window_at < 2.0:
            raise _Skip()
        else:
            im, source = self._adb_image(), "adb"
        side, quality, _ = MODES.get(self.mode, MODES["normal"])
        w, h = im.size
        k = side / max(w, h)
        made = {}
        for with_overlay in (False, True):
            if now - self.want[with_overlay] > 4.0 and not (first and not with_overlay):
                continue
            one = im
            if with_overlay and self.overlay_of:
                try:
                    ov = self.overlay_of()
                    if ov is not None:
                        if ov.size != im.size:
                            ov = ov.resize(im.size, Image.BILINEAR)
                        one = Image.alpha_composite(im.convert("RGBA"), ov).convert("RGB")
                except Exception:
                    pass
            if k < 1:
                one = one.resize((max(1, round(w * k)), max(1, round(h * k))), Image.BILINEAR)
            buf = io.BytesIO()
            one.save(buf, "JPEG", quality=quality)
            made[with_overlay] = buf.getvalue()
        return made, h >= w, source

    def _loop(self):
        while not self.stop.is_set():
            if time.monotonic() - max(self.want.values()) > 4.0:
                self.stop.wait(0.2)
                continue
            t0 = time.monotonic()
            try:
                made, portrait, source = self._grab()
                err = ""
            except _Skip:
                self.misses += 1
                self.stop.wait(0.02)
                continue
            except Exception as e:
                made, portrait, source, err = {}, self.portrait, self.source, str(e)
                self.stop.wait(1.0)
            with self.cond:
                for kind, jpeg in made.items():
                    if jpeg != self.out[kind][0]:
                        self.out[kind] = [jpeg, self.out[kind][1] + 1]
                self.jpeg, self.seq = self.out[False]
                self.portrait, self.source, self.error = portrait, source, err
                self.cond.notify_all()
            self.stop.wait(max(0.0, 1.0 / MODES.get(self.mode, MODES["normal"])[2] - (time.monotonic() - t0)))

    def frame(self, after, mode="normal", wait_s=3.0):
        if mode in MODES and mode != self.mode:
            self.mode = mode
        self.want[False] = time.monotonic()
        end = time.monotonic() + wait_s
        with self.cond:
            if after > self.seq:
                after = 0
            while self.seq <= after and not self.error and time.monotonic() < end:
                self.cond.wait(0.25)
                self.want[False] = time.monotonic()
            return (self.jpeg if self.seq > after else None), self.seq, self.error

    def stream(self, write, mode, overlay=False):
        if mode in MODES:
            self.mode = mode
        kind = bool(overlay)
        last, sent_at = 0, 0.0
        while not self.stop.is_set():
            self.want[kind] = time.monotonic()
            with self.cond:
                if last > self.out[kind][1]:
                    last = 0
                if self.out[kind][1] <= last:
                    self.cond.wait(0.5)
                jpeg, seq = self.out[kind]
            now = time.monotonic()
            if not jpeg or (seq <= last and now - sent_at < 2.0):
                continue
            write(b"--zc\r\nContent-Type: image/jpeg\r\nContent-Length: " + str(len(jpeg)).encode() + b"\r\n\r\n" + jpeg + b"\r\n")
            if seq > last:
                with self.cond:
                    self.sent = [x for x in self.sent if now - x[0] < 4.0] + [(now, len(jpeg))]
            last, sent_at = seq, now

    def stats(self):
        now = time.monotonic()
        with self.cond:
            got = [x for x in self.sent if now - x[0] < 4.0]
        return {"fps": round(len(got) / 4.0, 1), "kbps": round(sum(x[1] for x in got) / 4.0 / 1024), "source": self.source, "error": self.error,
                "misses": self.misses, "mode": self.mode}

    def device_size(self):
        if not self._wm or time.monotonic() - self._wm_at > 60:
            out = adb_bytes("shell", "wm size").decode("ascii", "replace")
            nums = [ln.split(":")[1].strip().split("x") for ln in out.splitlines() if ":" in ln and "x" in ln]
            if not nums:
                raise RuntimeError("the emulator did not say how big its screen is")
            a, b = (int(v) for v in nums[-1])
            self._wm, self._wm_at = (min(a, b), max(a, b)), time.monotonic()
        if not self.jpeg:
            try:
                self.portrait = self._grab(first=True)[1]
            except _Skip:
                pass
        short, long_ = self._wm
        return (short, long_) if self.portrait else (long_, short)

    def pixels(self, fx, fy):
        w, h = self.device_size()
        return int(min(max(fx, 0.0), 1.0) * (w - 1)), int(min(max(fy, 0.0), 1.0) * (h - 1))


class _Server(ThreadingHTTPServer):
    allow_reuse_address = False


class Remote:
    def __init__(self, backend):
        self.b = backend
        self.conf = load_conf()
        apply_picture(self.conf)
        self.stop = threading.Event()
        self.servers = {}
        self.bind_failed = set()
        self.lock = threading.Lock()
        self.screen = None

    def start(self):
        if not self.conf.get("on"):
            return False
        self.screen = Screen(self.stop)

        def overlay_image():
            win = getattr(self.b, "_overlay_win", None)
            get = getattr(win, "image", None)
            return get() if get else None
        self.screen.overlay_of = overlay_image
        threading.Thread(target=self._listen_loop, daemon=True).start()
        return True

    def close(self):
        self.stop.set()
        for srv in list(self.servers.values()):
            try:
                srv.shutdown()
                srv.server_close()
            except Exception:
                pass
        self.servers.clear()

    def _listen_loop(self):
        port = int(self.conf.get("port", 8765))
        while not self.stop.is_set():
            for addr in sorted(wanted_addresses(self.conf) - set(self.servers)):
                try:
                    srv = _Server((addr, port), self._handler())
                except OSError as e:
                    if addr not in self.bind_failed:
                        self.bind_failed.add(addr)
                        self.b.log(f"[remote] could not open the phone page on {addr}:{port}: {e}")
                    continue
                srv.daemon_threads = True
                self.servers[addr] = srv
                threading.Thread(target=srv.serve_forever, daemon=True).start()
                if addr != "127.0.0.1":
                    self.b.log(f"[remote] phone page: http://{addr}:{port}")
            self.stop.wait(20.0)

    @staticmethod
    def host_ok(host):
        name = (host or "").strip().lower()
        name = name[1:name.index("]")] if name.startswith("[") and "]" in name else name.rsplit(":", 1)[0]
        if name == "localhost" or name.endswith(".ts.net"):
            return True
        try:
            ipaddress.ip_address(name)
            return True
        except ValueError:
            return False

    def urls(self):
        port = int(self.conf.get("port", 8765))
        return sorted(f"http://{a}:{port}" for a in list(self.servers) if a != "127.0.0.1")

    def state(self, since):
        s = self.b.snapshot(since=since)
        keep = ("settings", "pills", "placer", "sim_note", "rematch_marked", "model_name", "models", "telemetry", "logs", "log_seq", "overlay_on")
        out = {k: s[k] for k in keep if k in s}
        out["settings"] = {k: v for k, v in s["settings"].items() if k in SHOWN_KEYS}
        out["pic"] = self.screen.stats()
        return out

    def do(self, path, data):
        if path == "/set":
            patch = {k: v for k, v in (data.get("patch") or {}).items() if k in SET_KEYS}
            if patch:
                self.b.update_settings(patch)
                self.b.emit({"type": "sync", "settings": dict(self.b.cfg)})
            return {"ok": True}
        if path == "/action":
            if data.get("action") not in ACTIONS:
                return {"ok": False, "error": "not allowed from the phone"}
            self.b.handle_action(data["action"], data)
            return {"ok": True}
        if path == "/tap":
            x, y = self.screen.pixels(float(data["x"]), float(data["y"]))
            adb_bytes("shell", f"input tap {x} {y}")
            return {"ok": True, "at": [x, y]}
        if path == "/swipe":
            x1, y1 = self.screen.pixels(float(data["x1"]), float(data["y1"]))
            x2, y2 = self.screen.pixels(float(data["x2"]), float(data["y2"]))
            ms = int(min(max(float(data.get("ms", 250)), 80), 1500))
            adb_bytes("shell", f"input swipe {x1} {y1} {x2} {y2} {ms}")
            return {"ok": True}
        if path == "/key":
            code = {"back": 4, "home": 3}.get(data.get("key"))
            if code is None:
                return {"ok": False, "error": "unknown key"}
            adb_bytes("shell", f"input keyevent {code}")
            return {"ok": True}
        if path == "/game":
            what = data.get("do")
            if what in ("stop", "restart"):
                adb_bytes("shell", f"am force-stop {crscan.PACKAGE}")
                self.b.log("[remote] game closed from the phone")
            if what in ("start", "restart"):
                if what == "restart":
                    time.sleep(1.0)
                adb_bytes("shell", f"monkey -p {crscan.PACKAGE} -c android.intent.category.LAUNCHER 1")
                self.b.log("[remote] game started from the phone")
            return {"ok": what in ("stop", "start", "restart")}
        return None

    def _handler(self):
        remote = self

        class H(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            server_version = "ZClash"
            wbufsize = 1 << 16
            disable_nagle_algorithm = True

            def log_message(self, *a):
                pass

            def send(self, code, body=b"", ctype="application/json", extra=()):
                if isinstance(body, (dict, list)):
                    body = json.dumps(body, separators=(",", ":")).encode()
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("X-Content-Type-Options", "nosniff")
                for k, v in extra:
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def ok(self):
                return remote.host_ok(self.headers.get("Host"))

            def do_GET(self):
                u = urlparse(self.path)
                q = parse_qs(u.query)
                try:
                    if not self.ok():
                        return self.send(403, {"error": "open it by the address the app shows"})
                    if u.path == "/":
                        return self.send(200, PAGE.read_bytes(), "text/html; charset=utf-8")
                    if u.path == "/state":
                        return self.send(200, remote.state(int(q.get("since", ["0"])[0])))
                    if u.path == "/stream":
                        self.send_response(200)
                        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=zc")
                        self.send_header("Cache-Control", "no-store")
                        self.send_header("Connection", "close")
                        self.end_headers()
                        self.close_connection = True
                        try:
                            self.connection.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 1 << 16)
                        except OSError:
                            pass

                        def write(part):
                            self.wfile.write(part)
                            self.wfile.flush()
                        try:
                            remote.screen.stream(write, q.get("q", ["normal"])[0], q.get("ov", ["0"])[0] == "1")
                        except OSError:
                            pass
                        return
                    if u.path == "/frame":
                        jpeg, seq, err = remote.screen.frame(int(q.get("after", ["0"])[0]), q.get("q", ["normal"])[0])
                        if err:
                            return self.send(503, {"error": err})
                        if not jpeg:
                            return self.send(204, b"", extra=[("X-Frame", str(seq))])
                        return self.send(200, jpeg, "image/jpeg", [("X-Frame", str(seq)), ("X-Source", remote.screen.source)])
                    self.send(404, {"error": "not found"})
                except (BrokenPipeError, ConnectionError):
                    pass
                except Exception as e:
                    self.send(500, {"error": str(e)})

            def do_POST(self):
                u = urlparse(self.path)
                try:
                    n = int(self.headers.get("Content-Length") or 0)
                    if n > 4096 or self.headers.get("X-ZC") != "1":
                        return self.send(400, {"error": "bad request"})
                    data = json.loads(self.rfile.read(n) or b"{}")
                    if not self.ok():
                        return self.send(403, {"error": "open it by the address the app shows"})
                    out = remote.do(u.path, data)
                    self.send(404 if out is None else 200, out or {"error": "not found"})
                except (BrokenPipeError, ConnectionError):
                    pass
                except Exception as e:
                    self.send(500, {"error": str(e)})

        return H
