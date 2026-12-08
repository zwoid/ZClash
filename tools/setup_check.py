import contextlib
import hashlib
import io
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import crscan
import paths
import replayctl


def _quiet(fn, *a):
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        fn(*a)
    return buf.getvalue().strip()


def game_version():
    out = crscan.adb("shell", f"dumpsys package {crscan.PACKAGE} | grep versionName", check=False, timeout=30)
    return out.strip().replace("versionName=", "") or None


def ensure(log=lambda s: None):
    adb = crscan.ADB
    if adb == "adb" and not shutil.which("adb"):
        return "LDPlayer was not found on this PC. Install LDPlayer, then start this app again."
    try:
        out = subprocess.run([adb, "devices"], capture_output=True, text=True, timeout=40,
                             stdin=subprocess.DEVNULL, creationflags=paths.NO_WINDOW).stdout
    except Exception as e:
        return f"LDPlayer's adb did not answer ({e})."
    devs = [ln.split()[0] for ln in out.splitlines()[1:] if ln.strip().endswith("device")]
    if not devs:
        return ("LDPlayer is not running, or its ADB debugging is off. Start LDPlayer; in its Settings > Other, "
                "set ADB debugging to 'Open local connection'.")
    if crscan.SERIAL not in devs:
        crscan.SERIAL = replayctl.SERIAL = devs[0]
    try:
        if "uid=0" not in crscan.adb("shell", "su -c id", check=False, timeout=20):
            return ("Root is off in LDPlayer. In its Settings > Other, switch on Root permission, "
                    "then restart LDPlayer.")
        if not crscan.adb("shell", f"pidof {crscan.PACKAGE}", check=False, timeout=20).strip():
            return "The game is not running. Start Clash Royale in LDPlayer."
        ver = game_version()
        if ver and ver != paths.SUPPORTED_GAME:
            msg = (f"This version of the game ({ver}) is not supported yet: the app was made for "
                   f"{paths.SUPPORTED_GAME}.")
            if not paths.DEBUG:
                return msg
            log("[setup] " + msg + " Going on anyway (our own copy).")
        local = paths.helper_binary()
        if not local.exists():
            return f"The memory helper is missing from the app's files ({local.name})."
        want = hashlib.md5(local.read_bytes()).hexdigest()
        have = crscan.su(f"md5sum {crscan.REMOTE_BIN}", check=False, timeout=20).split()
        if not have or have[0] != want:
            if crscan.alive():
                with contextlib.suppress(Exception):
                    crscan.text("quit")
            log("[setup] copying the memory helper into LDPlayer...")
            _quiet(crscan.cmd_deploy, [str(local)])
        txt = _quiet(crscan.cmd_start, [])
        if txt:
            log("[setup] " + txt)
        txt = _quiet(crscan.cmd_target, [])
        if txt:
            log("[setup] " + txt.splitlines()[0])
        if "alive=false" in crscan.text("status").splitlines()[0]:
            return "The memory helper could not find the game's process. Start the game, then wait a moment."
    except crscan.CrmemError as e:
        return f"Setting up the memory helper failed: {str(e)[:160]}"
    except Exception as e:
        return f"Setting up the memory helper failed: {type(e).__name__}: {str(e)[:140]}"
    return None


if __name__ == "__main__":
    print(ensure(print) or "ready")
