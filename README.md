# Android MDM Device Owner Provisioner

A small desktop GUI that wraps `adb`/`dpm` to provision an Android device
(phone, aftermarket head unit, etc.) as **Device Owner** for whichever MDM
agent you choose — without requiring you to remove the accounts already on
the device first.

Normal `adb shell dpm set-device-owner ...` refuses to run if any account
(Google, OEM cloud, etc.) is already on the device. This tool works around
that the same way every MDM vendor's own "ADB enrollment" docs do: it
**temporarily disables** the package that owns the account (commonly
`com.google.android.gms`), runs the provisioning call, then **re-enables
it immediately**. Nothing is removed — account data isn't touched, so things
like offline map downloads tied to that account survive.

## Why a GUI instead of just the raw commands

Because real devices disagree about exactly how they fail. This tool
attempts the plain command first, and only falls back to the
account-disable workaround if that specific error shows up. Every other
dpm failure (already has a device owner, setup wizard not finished, wrong
admin-receiver string, permission denial, secondary-user restriction) gets
its own specific explanation and, where possible, a button that does
something about it — instead of a wall of stack trace.

**Guarantee:** any package this tool disables gets re-enabled before the
run finishes, including if it fails partway through, raises an exception,
or you close the window mid-run (it's wrapped in a `finally`). The session
log file (`logs/session-*.log`) always has the exact command list, so if
something interrupts the Python process itself (crash, power loss) you can
still see what's left to manually re-enable.

## Requirements

- Python 3.9+ (tested with 3.12/3.13) — Tkinter ships with the standard
  python.org Windows/macOS installers. On Debian/Ubuntu Linux you may need
  `sudo apt install python3-tk` separately.
- Android SDK Platform Tools (`adb`) on your `PATH`.
- Optional: `aapt`/`apkanalyzer` from the Android SDK build-tools, if you
  want slightly better manifest-based receiver detection in the future —
  not required for v0.1, which detects receivers from the *installed*
  package on-device instead.

No third-party Python packages are required to run the app itself —
everything is standard library. `pytest` is only needed to run the test
suite.

## Running it

```
python run.py
```

### Windows 10 setup

1. **Python**: the python.org Windows installer bundles Tkinter by
   default, so nothing extra to install there.
2. **adb**: download [SDK Platform-Tools for Windows](https://dl.google.com/android/repository/platform-tools-latest-windows.zip)
   (or get it from the [official platform-tools page](https://developer.android.com/tools/releases/platform-tools)
   if that direct link ever moves), extract it somewhere permanent (e.g.
   `C:\platform-tools`), and add that folder to your user `PATH`
   environment variable. If `adb devices` already works in a terminal,
   you're set.
3. **Getting this repo**: either `git clone
   https://github.com/J-to-H/android-mdm-provisioner` (Git for Windows),
   or download the [repo as a ZIP](https://github.com/J-to-H/android-mdm-provisioner/archive/refs/heads/main.zip)
   directly and extract it.
4. **Run it**: open a terminal in the extracted folder and run
   `python run.py` (or `py run.py`, depending on how your install
   registered itself).
5. USB drivers for the head unit and the on-device "Allow USB
   debugging?" authorization prompt work exactly like your normal `adb`
   workflow — nothing about this tool changes that.

## Using it

1. **Device** — pick your head unit/phone from the dropdown (USB debugging
   must already be enabled and authorized). Click Refresh if it was just
   plugged in.
2. **MDM profile** — pick a saved profile (package name + admin-receiver
   component), or create a new one. `profiles.json` in the project root
   stores these and is plain JSON, so you can hand-edit or back it up.
   A ManageEngine preset is included with the known-good
   package/receiver pair; add your own for TripleUMDM, Hexnode, Headwind,
   etc. as you use them.
   - If you don't know the receiver string, install the APK first, then
     use **"Detect receiver from device"** — it inspects the installed
     package on the device itself and lists device-admin-capable
     receivers.
3. **Preflight check** — read-only. Shows Android version, whether a
   Device Owner is already set, whether the lock screen looks secure
   (heuristic — not reliable on every OEM build), and which accounts are
   currently present.
4. **Provision** — leave "Dry run" checked the first time to see exactly
   which commands would run without changing anything. Uncheck it and
   confirm the dialog to actually execute.
5. If it stops with "needs a decision" (accounts couldn't be mapped to a
   package automatically, another admin already present, setup wizard
   unfinished, etc.), the dialog + log tell you which **fallback action**
   button to use, or let you type package names directly into the manual
   picker.

## Known limitations / edge cases it does NOT fully automate

- **Lock screen detection is a heuristic.** `dumpsys lock_settings`'
  output format isn't stable across Android versions/OEMs, so when it
  can't tell, it says "unknown" rather than guessing. If provisioning
  fails for no other obvious reason, check Settings > Security manually.
- **`remove-active-admin` only works on test-only/debuggable admin
  apps.** On a production-signed MDM agent it will fail by design — the
  real fix is to unenroll from that MDM's own console, or factory reset.
- **Multi-user head units**: if the unit has more than one Android user
  profile configured, device-owner provisioning must target the primary
  user. The tool detects the resulting error but doesn't currently switch
  users for you.
- This only automates the ADB-side provisioning step. Final enrollment
  (pairing to your MDM server/console) still happens however that MDM
  normally does it (QR code, enrollment token, manual server URL, etc.)
  once Device Owner is set.

## Project layout

```
mdm_provisioner/
  adb.py           subprocess wrapper around adb/dpm — no policy logic
  parsing.py       pure text parsing (dumpsys output, error classification)
  workflow.py      the actual state machine / fallback decision tree
  profiles.py      load/save profiles.json
  logging_setup.py per-session log file
  app.py           Tkinter GUI, wires the above together
tests/             unit tests for parsing.py + workflow.py (no device needed)
run.py             entry point
profiles.json      your saved MDM profiles (created on first run)
logs/              session logs (created on first run)
```

## Running the tests

```
pip install pytest
pytest tests/ -v
```
