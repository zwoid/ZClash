import argparse
import datetime
import hashlib
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG_FILE = ROOT / "release_config.json"
OUT = ROOT / "dist" / "release"
MANIFEST_PATH = OUT / "manifest.json"
STAGE = ROOT / "dist" / "_stage"

ABOUT = """ZClash - a sparring bot for friendly battles and the training camp on a private server.

It plays with the RoyaleFish model by fabiospalla9-tech (https://github.com/fabiospalla9-tech/RoyaleFish,
Apache License 2.0) on the royalesim battle simulator (MIT and Apache-2.0).

The model's author asks that it is used offline only: against other models or against yourself. This app is
made for that - you, or a friend who knows, on the other side. Do not use it against people who have not
agreed to play a bot.
"""


def run(*cmd, **kw):
    print(">", " ".join(str(c) for c in cmd), flush=True)
    subprocess.run([str(c) for c in cmd], check=True, **kw)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def zip_dir(src_dir: Path, out_zip: Path, prefix: str = "") -> tuple[str, int]:
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    if out_zip.exists():
        out_zip.unlink()
    files = sorted(p for p in src_dir.rglob("*") if p.is_file())
    with zipfile.ZipFile(out_zip, "w", zipfile.ZIP_DEFLATED, compresslevel=6, allowZip64=True) as zf:
        for p in files:
            arc = p.relative_to(src_dir).as_posix()
            if prefix:
                arc = f"{prefix.rstrip('/')}/{arc}"
            zf.write(p, arc)
    return sha256_file(out_zip), out_zip.stat().st_size


def asset_url(repo: str, tag: str, filename: str, base_url: str | None) -> str:
    if base_url:
        return f"{base_url.rstrip('/')}/{filename}"
    return f"https://github.com/{repo}/releases/download/{tag}/{filename}"


def load_config() -> dict:
    return json.loads(CONFIG_FILE.read_text(encoding="utf-8"))


def load_prev_manifest() -> dict:
    if MANIFEST_PATH.exists():
        try:
            return json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"schema": 1, "models": {}}


def build_runtime(cfg: dict, python_dir: Path, base_url: str | None) -> dict:
    if not (python_dir / "python.exe").exists():
        raise SystemExit(
            f"Python runtime folder not found at {python_dir}.\n"
            f"Pass --python-dir <path-to-python_cpu> (e.g. D:\\clsh_lean\\python_cpu) or place python_cpu/ here."
        )
    asset = cfg["runtime_asset"]
    out_zip = OUT / asset
    print(f"[runtime] zipping {python_dir} -> {out_zip} ...", flush=True)
    digest, size = zip_dir(python_dir, out_zip, prefix="python")
    return {
        "version": cfg["runtime_version"],
        "url": asset_url(cfg["github_repo"], cfg["runtime_tag"], asset, base_url),
        "sha256": digest,
        "size": size,
    }


def build_app(cfg: dict, version: str, base_url: str | None, skip_cargo: bool) -> dict:
    stage = STAGE / "app"
    if stage.exists():
        shutil.rmtree(stage)
    (stage / "tools").mkdir(parents=True)
    for p in sorted((ROOT / "tools").glob("*.py")):
        if "_before_" in p.name:
            continue
        shutil.copy2(p, stage / "tools" / p.name)

    rf_dst = stage / "royale" / "rf"
    rf_dst.mkdir(parents=True)
    for f in ("fish_server.py", "rf_play.py", "decks.json", "LICENSE", "NOTICE"):
        src = ROOT / "royale" / "rf" / f
        if src.exists():
            shutil.copy2(src, rf_dst / f)
    shutil.copytree(
        ROOT / "royale" / "rf" / "royalefish12m",
        rf_dst / "royalefish12m",
        ignore=shutil.ignore_patterns("__pycache__"),
    )

    (stage / "gamedata").mkdir()
    for f in ("cards.json", "sim_tables.json"):
        src = ROOT / "gamedata" / f
        if src.exists():
            shutil.copy2(src, stage / "gamedata" / f)

    crmem_bin = ROOT / "crmem" / "crmem"
    if not skip_cargo:
        try:
            run(
                "cargo", "build", "--release", "--target", "x86_64-unknown-linux-musl",
                "--target-dir", "target-app", cwd=ROOT / "crmem",
            )
            crmem_bin = ROOT / "crmem" / "target-app" / "x86_64-unknown-linux-musl" / "release" / "crmem"
        except Exception as e:
            if crmem_bin.exists():
                print(f"[app] cargo build failed ({e}); reusing prebuilt {crmem_bin}", flush=True)
            else:
                raise
    if not crmem_bin.exists():
        raise SystemExit(f"crmem binary not found at {crmem_bin}")
    (stage / "crmem").mkdir()
    shutil.copy2(crmem_bin, stage / "crmem" / "crmem")
    (stage / "ABOUT.txt").write_text(ABOUT, encoding="utf-8")

    asset = f"app-v{version}.zip"
    out_zip = OUT / asset
    digest, size = zip_dir(stage, out_zip)
    print(f"[app] {out_zip.name} ({size / 1e6:.2f} MB, sha256 {digest[:12]})", flush=True)
    return {
        "version": version,
        "url": asset_url(cfg["github_repo"], f"v{version}", asset, base_url),
        "sha256": digest,
        "size": size,
    }


def build_ui(cfg: dict, version: str, base_url: str | None, framework_dependent: bool = False) -> dict:
    pub = STAGE / "ui_publish"
    if pub.exists():
        shutil.rmtree(pub)
    args = [
        "dotnet", "publish", ROOT / "ui" / "ZClashUI.csproj",
        "-c", "Release", "-r", "win-x64",
        f"-p:ZClashRepo={cfg['github_repo']}",
        "-p:DebugType=none", "-o", pub,
    ]
    if framework_dependent:
        args += ["--self-contained", "false"]
    else:
        args += [
            "--self-contained", "true",
            "-p:PublishSingleFile=true",
            "-p:IncludeNativeLibrariesForSelfExtract=true",
            "-p:EnableCompressionInSingleFile=true",
        ]
    run(*args)

    asset = f"ui-v{version}.zip"
    out_zip = OUT / asset
    digest, size = zip_dir(pub, out_zip)
    print(f"[ui] {out_zip.name} ({size / 1e6:.2f} MB, sha256 {digest[:12]})", flush=True)
    return {
        "version": version,
        "url": asset_url(cfg["github_repo"], f"v{version}", asset, base_url),
        "sha256": digest,
        "size": size,
    }


def build_installer(cfg: dict, framework_dependent: bool = False) -> Path:
    pub = STAGE / "installer_publish"
    if pub.exists():
        shutil.rmtree(pub)
    args = [
        "dotnet", "publish", ROOT / "installer" / "ZClashSetup.csproj",
        "-c", "Release", "-r", "win-x64",
        f"-p:ZClashRepo={cfg['github_repo']}",
        "-p:DebugType=none", "-o", pub,
    ]
    if framework_dependent:
        args += ["--self-contained", "false"]
    else:
        args += [
            "--self-contained", "true",
            "-p:PublishSingleFile=true",
            "-p:IncludeNativeLibrariesForSelfExtract=true",
            "-p:EnableCompressionInSingleFile=true",
        ]
    run(*args)
    out_exe = OUT / "ZClash-Setup.exe"
    shutil.copy2(pub / "ZClash-Setup.exe", out_exe)
    if framework_dependent:
        for f in pub.iterdir():
            if f.name != "ZClash-Setup.exe" and f.is_file():
                shutil.copy2(f, OUT / f.name)
    print(f"[installer] {out_exe.name} ({out_exe.stat().st_size / 1e6:.2f} MB)", flush=True)
    return out_exe


def index_models(cfg: dict, models_dir: Path, base_url: str | None, prev_models: dict) -> dict:
    out = {}
    for key, info in cfg["models"].items():
        fname = info["file"]
        p = models_dir / fname
        if p.exists():
            digest, size = sha256_file(p), p.stat().st_size
            print(f"[model] {key}: {fname} ({size / 1e6:.1f} MB, sha256 {digest[:12]})", flush=True)
        elif key in prev_models:
            digest, size = prev_models[key]["sha256"], prev_models[key]["size"]
            print(f"[model] {key}: kept hash from previous manifest.json", flush=True)
        else:
            print(f"[model] WARNING: {p} not found; skipping {key}", flush=True)
            continue
        out[key] = {
            "name": info["name"],
            "file": fname,
            "required": bool(info.get("required", False)),
            "url": asset_url(cfg["github_repo"], cfg["models_tag"], fname, base_url),
            "sha256": digest,
            "size": size,
        }
    return out


def main():
    ap = argparse.ArgumentParser(description="Build modular ZClash GitHub Release assets.")
    ap.add_argument("--version", required=True, help="Release version, e.g. 1.0.0 or 1.0.1")
    ap.add_argument("--all", action="store_true", help="Build runtime, ui, app, installer, and index models")
    ap.add_argument("--app-only", action="store_true", help="Fast path: rebuild ONLY app-vX.Y.Z.zip + manifest.json")
    ap.add_argument("--app", action="store_true", help="Rebuild app-vX.Y.Z.zip")
    ap.add_argument("--ui", action="store_true", help="Rebuild ui-vX.Y.Z.zip")
    ap.add_argument("--runtime", action="store_true", help="Rebuild runtime zip from python_cpu")
    ap.add_argument("--installer", action="store_true", help="Rebuild ZClash-Setup.exe")
    ap.add_argument("--models", action="store_true", help="Re-hash models from --models-dir")
    ap.add_argument("--python-dir", type=Path, default=ROOT / "python_cpu", help="Path to assembled CPU Python folder")
    ap.add_argument("--models-dir", type=Path, default=ROOT / "royale" / "rf" / "models", help="Path to .pt model files")
    ap.add_argument("--base-url", default=None, help="Override download URL base (e.g. http://127.0.0.1:8789 for local test)")
    ap.add_argument("--skip-cargo", action="store_true", help="Reuse existing crmem/crmem instead of running cargo build")
    ap.add_argument("--framework-dependent", action="store_true", help="Build tiny .NET binaries (requires .NET 10 installed; great for fast local tests)")
    a = ap.parse_args()

    cfg = load_config()
    OUT.mkdir(parents=True, exist_ok=True)
    STAGE.mkdir(parents=True, exist_ok=True)

    do_app = a.all or a.app_only or a.app
    do_ui = a.all or a.ui
    do_rt = a.all or a.runtime
    do_inst = a.all or a.installer
    do_models = a.all or a.models

    if not any((do_app, do_ui, do_rt, do_inst, do_models)):
        ap.error("Specify --all, --app-only, or one or more of --app --ui --runtime --installer --models")

    manifest = load_prev_manifest()
    manifest["schema"] = 1
    manifest["version"] = a.version
    manifest["repo"] = cfg["github_repo"]
    manifest["published_at"] = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    to_upload = []
    if do_rt:
        manifest["runtime"] = build_runtime(cfg, a.python_dir, a.base_url)
        to_upload.append((cfg["runtime_tag"], cfg["runtime_asset"]))
    if do_ui:
        manifest["ui"] = build_ui(cfg, a.version, a.base_url, framework_dependent=a.framework_dependent)
        to_upload.append((f"v{a.version}", f"ui-v{a.version}.zip"))
    if do_app:
        manifest["app"] = build_app(cfg, a.version, a.base_url, skip_cargo=a.skip_cargo)
        to_upload.append((f"v{a.version}", f"app-v{a.version}.zip"))
    if do_models or not manifest.get("models"):
        manifest["models"] = index_models(cfg, a.models_dir, a.base_url, manifest.get("models") or {})
        if do_models:
            to_upload.append((cfg["models_tag"], "*.pt model files from " + str(a.models_dir)))
    if do_inst:
        build_installer(cfg, framework_dependent=a.framework_dependent)
        to_upload.append((f"v{a.version}", "ZClash-Setup.exe"))

    MANIFEST_PATH.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    to_upload.append((f"v{a.version}", "manifest.json"))

    print("\n=== Done! Files in dist\\release\\ ===")
    for tag, item in to_upload:
        print(f"  Upload to GitHub Release tag [{tag}]:  {item}")


if __name__ == "__main__":
    main()
