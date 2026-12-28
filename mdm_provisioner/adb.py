"""Thin subprocess wrapper around the `adb` and `dpm` command line tools.

Every function here is a pure "run a command, return structured result"
call — no GUI code and no policy decisions live in this module. That
keeps it unit-testable and keeps `workflow.py` the single place that
decides what a given output *means*.
"""
from __future__ import annotations

import dataclasses
import shutil
import subprocess
from typing import List, Optional


class AdbNotFoundError(RuntimeError):
    """Raised when the `adb` binary can't be located on PATH."""


@dataclasses.dataclass
class CommandResult:
    args: List[str]
    returncode: int
    stdout: str
    stderr: str

    @property
    def ok(self) -> bool:
        return self.returncode == 0

    @property
    def combined(self) -> str:
        return (self.stdout + "\n" + self.stderr).strip()


@dataclasses.dataclass
class Device:
    serial: str
    state: str  # "device", "unauthorized", "offline", "no permissions", ...
    extra: str = ""  # whatever adb prints after state (model, transport_id, ...)

    @property
    def is_ready(self) -> bool:
        return self.state == "device"


def find_adb() -> str:
    path = shutil.which("adb")
    if not path:
        raise AdbNotFoundError(
            "adb was not found on PATH. Install the Android SDK platform-tools "
            "and make sure its folder is in your PATH, then restart this app."
        )
    return path


def _run(args: List[str], timeout: float = 30.0) -> CommandResult:
    adb = find_adb()
    full_args = [adb] + args
    try:
        proc = subprocess.run(
            full_args,
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        return CommandResult(full_args, proc.returncode, proc.stdout, proc.stderr)
    except subprocess.TimeoutExpired as exc:
        return CommandResult(
            full_args,
            returncode=-1,
            stdout=exc.stdout or "",
            stderr=(exc.stderr or "") + f"\n[TIMEOUT after {timeout}s]",
        )


def list_devices() -> List[Device]:
    """Return every device/emulator adb currently knows about, any state."""
    result = _run(["devices", "-l"])
    devices: List[Device] = []
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line or line.startswith("List of devices"):
            continue
        parts = line.split(None, 2)
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        extra = parts[2] if len(parts) > 2 else ""
        devices.append(Device(serial=serial, state=state, extra=extra))
    return devices


def shell(serial: str, shell_args: List[str], timeout: float = 30.0) -> CommandResult:
    return _run(["-s", serial, "shell"] + shell_args, timeout=timeout)


def install_apk(serial: str, apk_path: str, replace: bool = True, timeout: float = 120.0) -> CommandResult:
    args = ["-s", serial, "install"]
    if replace:
        args.append("-r")
    args.append(apk_path)
    return _run(args, timeout=timeout)


def set_device_owner(serial: str, package: str, admin_receiver: str, timeout: float = 30.0) -> CommandResult:
    component = f"{package}/{admin_receiver}"
    return shell(serial, ["dpm", "set-device-owner", component], timeout=timeout)


def remove_active_admin(serial: str, package: str, admin_receiver: str, timeout: float = 30.0) -> CommandResult:
    component = f"{package}/{admin_receiver}"
    return shell(serial, ["dpm", "remove-active-admin", component], timeout=timeout)


def disable_user_package(serial: str, package: str, user: int = 0, timeout: float = 30.0) -> CommandResult:
    return shell(serial, ["pm", "disable-user", "--user", str(user), package], timeout=timeout)


def enable_package(serial: str, package: str, timeout: float = 30.0) -> CommandResult:
    return shell(serial, ["pm", "enable", package], timeout=timeout)


def list_packages(serial: str, disabled_only: bool = False, timeout: float = 30.0) -> CommandResult:
    args = ["pm", "list", "packages"]
    if disabled_only:
        args.append("-d")
    return shell(serial, args, timeout=timeout)


def dumpsys_account(serial: str, timeout: float = 30.0) -> CommandResult:
    return shell(serial, ["dumpsys", "account"], timeout=timeout)


def dumpsys_device_policy(serial: str, timeout: float = 30.0) -> CommandResult:
    return shell(serial, ["dumpsys", "device_policy"], timeout=timeout)


def dumpsys_lock_settings(serial: str, timeout: float = 30.0) -> CommandResult:
    return shell(serial, ["dumpsys", "lock_settings"], timeout=timeout)


def get_prop(serial: str, prop: str, timeout: float = 15.0) -> CommandResult:
    return shell(serial, ["getprop", prop], timeout=timeout)


def put_global_setting(serial: str, key: str, value: str, timeout: float = 15.0) -> CommandResult:
    return shell(serial, ["settings", "put", "global", key, value], timeout=timeout)


def put_secure_setting(serial: str, key: str, value: str, timeout: float = 15.0) -> CommandResult:
    return shell(serial, ["settings", "put", "secure", key, value], timeout=timeout)


def adb_root(serial: str, timeout: float = 15.0) -> CommandResult:
    return _run(["-s", serial, "root"], timeout=timeout)


def dump_package(serial: str, package: str, timeout: float = 20.0) -> CommandResult:
    return shell(serial, ["dumpsys", "package", package], timeout=timeout)
