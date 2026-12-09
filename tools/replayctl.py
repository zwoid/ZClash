import os
import struct
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths
ADB = paths.find_adb()
SERIAL = os.environ.get("CRMEM_SERIAL", "emulator-5554")

ARENA = (450, 700)
CLOSE_BTN = (55, 680)
PLAY_BTN = (55, 798)
REWIND_BTN = (233, 1150)


def screencap():
    raw = subprocess.run([ADB, "-s", SERIAL, "exec-out", "screencap"], capture_output=True, timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    w, h = struct.unpack_from("<II", raw, 0)
    body = w * h * 4
    return Image.frombuffer("RGBA", (w, h), raw[len(raw) - body:], "raw", "RGBA", 0, 1).convert("RGB")


def shell(cmd):
    subprocess.run([ADB, "-s", SERIAL, "shell", cmd], timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def tap(xy):
    subprocess.run([ADB, "-s", SERIAL, "shell", "input", "tap", str(xy[0]), str(xy[1])], timeout=20, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def avg(im, xy, r=6):
    box = im.crop((xy[0] - r, xy[1] - r, xy[0] + r, xy[1] + r))
    px = list(box.getdata())
    return tuple(sum(c[i] for c in px) / len(px) for i in range(3))


def controls_visible(im):
    r, g, b = avg(im, (CLOSE_BTN[0] - 25, CLOSE_BTN[1] + 20), 3)
    cr, cg, cb = avg(im, CLOSE_BTN, 2)
    return r > 115 and r - g > 60 and min(cr, cg, cb) > 220


def paused(im):
    r, g, b = avg(im, (PLAY_BTN[0] - 2, PLAY_BTN[1]), 3)
    return r > 200 and g > 200 and b > 200


def wait_hidden():
    for _ in range(20):
        if not controls_visible(screencap()):
            return
        time.sleep(0.5)
    raise SystemExit("replay controls never hid")


def clock_running():
    def digits():
        return screencap().crop((760, 246, 875, 288)).convert("L").point(lambda v: 255 if v > 215 else 0).tobytes()
    a = digits()
    time.sleep(1.3)
    return digits() != a


def press(button):
    wait_hidden()
    shell(f"input tap {ARENA[0]} {ARENA[1]}; input tap {button[0]} {button[1]}")
    time.sleep(0.5)


def set_paused(want, known_opposite=False):
    for i in range(4):
        if not (known_opposite and i == 0) and (not clock_running()) == want:
            if not want:
                return
            time.sleep(2.0)
            if not clock_running():
                return
        press(PLAY_BTN)
    raise SystemExit("play/pause button did not respond")


def main(argv):
    cmd = argv[0] if argv else "state"
    if cmd == "state":
        print("playing" if clock_running() else "paused")
    elif cmd == "pause":
        set_paused(True)
    elif cmd == "play":
        set_paused(False)
    elif cmd == "run":
        secs = float(argv[1])
        set_paused(False)
        time.sleep(max(0.0, secs))
        set_paused(True)
        print("now paused (playback ran a few seconds longer than asked: checking the clock takes time)")
    elif cmd == "rewind":
        press(REWIND_BTN)
        set_paused(True)
    elif cmd == "shot":
        wait_hidden()
        screencap().save(argv[1])
    else:
        raise SystemExit(__doc__)


if __name__ == "__main__":
    main(sys.argv[1:])
