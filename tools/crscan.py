import os
import shlex
import socket
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import paths

ROOT = paths.ROOT
ADB = paths.find_adb()
SERIAL = os.environ.get("CRMEM_SERIAL", "emulator-5554")
PORT = int(os.environ.get("CRMEM_PORT", "47800"))
PACKAGE = os.environ.get("CRMEM_PACKAGE", "com.supercell.clashroyale")
LOCAL_BIN = paths.helper_binary()
REMOTE_BIN = "/data/local/tmp/crmem"
REMOTE_LOG = "/data/local/tmp/crmem.log"

HELP = """\
  deploy                         push the helper binary to the emulator
  start | stop | ping | status   helper lifecycle
  target [pid|name] [vm|mem]     select the process (default: the game package)
"""


class CrmemError(Exception):
    pass


def adb(*args, timeout=60, check=True):
    r = subprocess.run([ADB, "-s", SERIAL, *args], capture_output=True, text=True, timeout=timeout,
                       stdin=subprocess.DEVNULL, creationflags=paths.NO_WINDOW)
    if check and r.returncode != 0:
        raise CrmemError(f"adb {' '.join(args)} failed: {(r.stderr or r.stdout).strip()}")
    return r.stdout


def su(cmd, timeout=60, check=True):
    return adb("shell", "su -c " + shlex.quote(cmd), timeout=timeout, check=check)


def request(line, timeout=600):
    try:
        s = socket.create_connection(("127.0.0.1", PORT), timeout=5)
    except OSError as e:
        raise CrmemError(f"cannot reach the helper on 127.0.0.1:{PORT} ({e}); run 'start' first") from e
    with s:
        s.settimeout(timeout)
        s.sendall(line.encode() + b"\n")
        f = s.makefile("rb")
        header = f.readline()
        if not header:
            raise CrmemError("helper closed the connection (not running? run 'start')")
        tag, _, n = header.decode().strip().partition(" ")
        payload = f.read(int(n))
        if tag != "OK":
            raise CrmemError(payload.decode(errors="replace"))
        return payload


def text(line):
    return request(line).decode(errors="replace")


def read_mem(addr, length):
    return request(f"read {addr:x} {length}")


def alive():
    try:
        return text("ping")
    except (CrmemError, OSError):
        return None


def cmd_deploy(args):
    local = Path(args[0]) if args else LOCAL_BIN
    if not local.exists():
        raise CrmemError(f"{local} not found; build it first: "
                         "cargo build --release --target x86_64-unknown-linux-musl (in crmem/)")
    adb("push", str(local), REMOTE_BIN, timeout=120)
    su(f"chmod 755 {REMOTE_BIN}")
    print(su(f"{REMOTE_BIN} version").strip(), "deployed to", REMOTE_BIN)


def cmd_start(args):
    adb("forward", f"tcp:{PORT}", f"tcp:{PORT}")
    banner = alive()
    if banner:
        print("already running:", banner)
        return
    su(f"setsid {REMOTE_BIN} serve {PORT} >{REMOTE_LOG} 2>&1 </dev/null &", timeout=20)
    for _ in range(50):
        banner = alive()
        if banner:
            print("started:", banner)
            return
        time.sleep(0.1)
    log = su(f"cat {REMOTE_LOG}", check=False).strip()
    raise CrmemError(f"helper did not come up. Log: {log or '(empty)'}")


def cmd_stop(args):
    if alive():
        print(text("quit"))
    else:
        print("not running")
    adb("forward", "--remove", f"tcp:{PORT}", check=False)


def cmd_target(args):
    print(text("target " + " ".join(args or [PACKAGE])))


def passthrough(name):
    return lambda args: print(text(" ".join([name, *args])).rstrip())


COMMANDS = {
    "deploy": cmd_deploy, "start": cmd_start, "stop": cmd_stop, "target": cmd_target,
    "ping": passthrough("ping"), "status": passthrough("status"),
    "help": lambda args: print(HELP),
}


def run(argv):
    if not argv:
        print(HELP)
        return 0
    fn = COMMANDS.get(argv[0])
    if fn is None:
        print(f"unknown command '{argv[0]}' (try: help)", file=sys.stderr)
        return 2
    try:
        fn(argv[1:])
        return 0
    except CrmemError as e:
        print(f"error: {e}", file=sys.stderr)
    except (ValueError, IndexError) as e:
        print(f"error: bad arguments ({e})", file=sys.stderr)
    except subprocess.TimeoutExpired as e:
        print(f"error: adb timed out ({e})", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(run(sys.argv[1:]))
