import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RELEASE = (ROOT / "release.flag").exists()
DEBUG = not RELEASE
_ENV_DATA = os.environ.get("ZCLASH_DATA")
DATA = Path(_ENV_DATA) if _ENV_DATA else ((Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "ZClash") if RELEASE else ROOT)
DATA.mkdir(parents=True, exist_ok=True)
MODELS_DIR = (DATA / "models") if RELEASE else (ROOT / "royale" / "rf" / "models")
LOGS = DATA / "logs"
LOGS_FLAG = DATA / "logs.on"
LOGS_ON = DEBUG or LOGS_FLAG.exists()


def set_logs(on):
    global LOGS_ON
    try:
        if on:
            LOGS_FLAG.write_text("on")
        elif LOGS_FLAG.exists():
            LOGS_FLAG.unlink()
    except OSError:
        pass
    LOGS_ON = DEBUG or bool(on)
    return LOGS_ON
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
SUPPORTED_GAME = "17.456.261206"
_BUNDLED_PY = ROOT / "python" / "python.exe"
_CPU_PY = ROOT / "python_cpu" / "python.exe"


def python_for(kind):
    if _BUNDLED_PY.exists():
        return _BUNDLED_PY
    if os.environ.get("ZCLASH_CPU") == "1" and _CPU_PY.exists():
        return _CPU_PY
    return ROOT / "royale" / "venv" / "Scripts" / "python.exe"


def model_file(filename):
    p = MODELS_DIR / filename
    if p.exists():
        return p
    bundled = ROOT / "royale" / "rf" / "models" / filename
    return bundled if bundled.exists() else p


def helper_binary():
    p = ROOT / "crmem" / "crmem"
    return p if p.exists() else ROOT / "crmem" / "target" / "x86_64-unknown-linux-musl" / "release" / "crmem"


def find_adb():
    if os.environ.get("CRMEM_ADB"):
        return os.environ["CRMEM_ADB"]
    dirs = []
    try:
        import winreg
        for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(hive, r"Software\XuanZhi") as top:
                    for i in range(winreg.QueryInfoKey(top)[0]):
                        name = winreg.EnumKey(top, i)
                        if not name.lower().startswith("ldplayer"):
                            continue
                        try:
                            with winreg.OpenKey(top, name) as k:
                                dirs.append(Path(winreg.QueryValueEx(k, "InstallDir")[0]))
                        except OSError:
                            pass
            except OSError:
                pass
    except ImportError:
        pass
    for drive in "CDEF":
        for sub in ("LDPlayer/LDPlayer14", "LDPlayer/LDPlayer9", "LDPlayer/LDPlayer4.0", "Program Files/LDPlayer/LDPlayer9"):
            dirs.append(Path(f"{drive}:/{sub}"))
    for d in dirs:
        try:
            if (d / "adb.exe").exists():
                return str(d / "adb.exe")
        except OSError:
            pass
    return "adb"
