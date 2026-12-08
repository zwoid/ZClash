# ZClash

Clash Royale bot + overlay for LDPlayer 14. Reads the live game state from memory (read-only), runs it through RoyaleSim + 12.67M policy models (RoyaleFish generalist/Minion Giant + my own delay-trained deck specialists), draws the planned play over the emulator, and can place cards automatically via mouse or ADB.

> **Disclaimer:** third-party tools break Supercell's Terms of Service and can get your account banned.
> Use at your own risk. I'm not responsible for any bans or other consequences.

## Install

Download **[ZClash-Setup.exe](https://github.com/zwoid/ZClash/releases/latest/download/ZClash-Setup.exe)** and run it.

It installs to `%LOCALAPPDATA%\ZClash`, downloads the bundled Python runtime once, and lets you pick which models to grab up front (you can download other deck models later from the Model tab). Updates check automatically on launch.

## Setup

You need Windows 10/11 (x64), **LDPlayer 14 (x86_64)**, and **Clash Royale `17.456.261206`** (offsets are hardcoded per game version).

In LDPlayer (`Settings -> Other`):
- Turn on **Root permission** (restart LDPlayer after)
- Set **ADB debugging** to **Open local connection**

Then:
1. Open Clash Royale in LDPlayer.
2. Open ZClash and hit **Connect** (pushes and starts the `crmem` memory reader).
3. Go into a match or Training Camp, open **Calibration**, drag the markers onto your towers/cards, and hit **Save**.
4. Press **F8** (changeable in *Auto place*) to arm/pause.

## Layout

- `crmem/` - Rust read-only memory reader (`process_vm_readv` / `/proc/<pid>/mem`, no writes or injection)
- `tools/` - memory dumper, RoyaleSim bridge, policy worker, overlay, auto-placer, backend
- `royale/rf/` - RoyaleFish 12.67M inference server (`.pt` weights live in Releases)
- `ui/` - WPF desktop UI (`ZClashUI.exe`)
- `installer/` & `shared/` - `ZClash-Setup.exe` and the manifest auto-updater
- `release.py` - builds split GitHub release zips

## Credits

Uses the [RoyaleFish](https://github.com/fabiospalla9-tech/RoyaleFish) architecture and generalist / Minion Giant checkpoints (Apache-2.0) along with RoyaleSim (MIT / Apache-2.0); the other delay-trained deck models (`Z-*-delay-r300.pt`) were trained separately. See `royale/rf/LICENSE` and `royale/rf/NOTICE`.

Not affiliated with Supercell. No game files included. Offsets break on game updates and get fixed whenever I get around to it.
