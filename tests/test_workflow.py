"""Tests for the workflow state machine using a fake `adb` module so no
real device or `adb` binary is required."""
import os
import sys
import types

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mdm_provisioner import workflow
from mdm_provisioner.adb import CommandResult
from mdm_provisioner.profiles import MdmProfile


class FakeAdb:
    """Scripted responses keyed by the adb subcommand, enough to drive
    the branches in workflow.py without touching real hardware."""

    def __init__(self, script):
        self.script = script  # dict: key -> CommandResult
        self.calls = []

    def _resp(self, key, default_ok="(ok)"):
        self.calls.append(key)
        if key in self.script:
            return self.script[key]
        args = list(key) if isinstance(key, tuple) else [str(key)]
        return CommandResult([str(a) for a in args], 0, default_ok, "")

    def set_device_owner(self, serial, package, admin_receiver, timeout=30.0):
        return self._resp(("set_device_owner", package, admin_receiver))

    def dumpsys_account(self, serial, timeout=30.0):
        return self._resp("dumpsys_account")

    def disable_user_package(self, serial, package, user=0, timeout=30.0):
        return self._resp(("disable", package), default_ok="new state: disabled")

    def enable_package(self, serial, package, timeout=30.0):
        return self._resp(("enable", package))

    def dumpsys_device_policy(self, serial, timeout=30.0):
        return self._resp("dumpsys_device_policy", default_ok="No device owner set.")

    def dump_package(self, serial, package, timeout=30.0):
        return self._resp(("dump_package", package), default_ok="")

    def install_apk(self, serial, apk_path, replace=True, timeout=120.0):
        return self._resp(("install", apk_path), default_ok="Success")

    def get_prop(self, serial, prop, timeout=15.0):
        return self._resp(("getprop", prop), default_ok="14")

    def dumpsys_lock_settings(self, serial, timeout=30.0):
        return self._resp("dumpsys_lock_settings", default_ok="")

    def put_global_setting(self, serial, key, value, timeout=15.0):
        return self._resp(("global", key, value))

    def put_secure_setting(self, serial, key, value, timeout=15.0):
        return self._resp(("secure", key, value))

    def adb_root(self, serial, timeout=15.0):
        return self._resp("adb_root", default_ok="restarting adbd as root")

    def remove_active_admin(self, serial, package, admin_receiver, timeout=30.0):
        return self._resp(("remove_admin", package, admin_receiver))


def _install_fake(monkeypatch, fake):
    monkeypatch.setattr(workflow, "adb", fake)


def test_direct_success_no_accounts(monkeypatch):
    fake = FakeAdb({
        ("set_device_owner", "com.me.mdm", ".Receiver"): CommandResult([], 0, "Success", ""),
    })
    _install_fake(monkeypatch, fake)
    profile = MdmProfile(name="t", package="com.me.mdm", admin_receiver=".Receiver")
    logs = []
    result = workflow.run_full_workflow("SERIAL", profile, log=logs.append, install_apk=False)
    assert result.success
    assert not any(c[0] == "disable" for c in fake.calls if isinstance(c, tuple))


def test_accounts_present_then_workaround_succeeds(monkeypatch):
    attempts = {"n": 0}

    class Scripted(FakeAdb):
        def set_device_owner(self, serial, package, admin_receiver, timeout=30.0):
            attempts["n"] += 1
            self.calls.append("set_device_owner")
            if attempts["n"] == 1:
                return CommandResult(
                    [], 1, "",
                    "IllegalStateException: already some accounts on the device",
                )
            return CommandResult([], 0, "Success", "")

    fake = Scripted({
        "dumpsys_account": CommandResult(
            [], 0, "Account {name=a@b.com, type=com.google}", ""
        ),
    })
    _install_fake(monkeypatch, fake)
    profile = MdmProfile(name="t", package="com.me.mdm", admin_receiver=".Receiver")
    logs = []
    result = workflow.run_full_workflow("SERIAL", profile, log=logs.append, install_apk=False)
    assert result.success
    # must have disabled gms (from KNOWN_AUTHENTICATOR_PACKAGES fallback) and
    # re-enabled it afterward, even though the second attempt succeeded.
    assert ("disable", "com.google.android.gms") in fake.calls
    assert ("enable", "com.google.android.gms") in fake.calls


def test_accounts_present_workaround_fails_still_reenables(monkeypatch):
    class Scripted(FakeAdb):
        def set_device_owner(self, serial, package, admin_receiver, timeout=30.0):
            self.calls.append("set_device_owner")
            return CommandResult([], 1, "", "already some accounts on the device")

    fake = Scripted({
        "dumpsys_account": CommandResult(
            [], 0, "Account {name=a@b.com, type=com.google}", ""
        ),
    })
    _install_fake(monkeypatch, fake)
    profile = MdmProfile(name="t", package="com.me.mdm", admin_receiver=".Receiver")
    logs = []
    result = workflow.run_full_workflow("SERIAL", profile, log=logs.append, install_apk=False)
    assert not result.success
    # even on failure, the disabled package must be re-enabled
    assert ("disable", "com.google.android.gms") in fake.calls
    assert ("enable", "com.google.android.gms") in fake.calls


def test_already_device_owner_branch(monkeypatch):
    fake = FakeAdb({
        ("set_device_owner", "com.me.mdm", ".Receiver"): CommandResult(
            [], 1, "", "device owner is already set."
        ),
        "dumpsys_device_policy": CommandResult(
            [], 0, "Device Owner:\n  admin=com.other.mdm/.Other\n", ""
        ),
    })
    _install_fake(monkeypatch, fake)
    profile = MdmProfile(name="t", package="com.me.mdm", admin_receiver=".Receiver")
    logs = []
    result = workflow.run_full_workflow("SERIAL", profile, log=logs.append, install_apk=False)
    assert not result.success
    assert result.existing_device_owner == "com.other.mdm/.Other"
    assert "com.other.mdm/.Other" in result.message


def test_dry_run_makes_no_calls(monkeypatch):
    fake = FakeAdb({})
    _install_fake(monkeypatch, fake)
    profile = MdmProfile(name="t", package="com.me.mdm", admin_receiver=".Receiver", apk_path="/tmp/x.apk")
    logs = []
    result = workflow.run_full_workflow("SERIAL", profile, log=logs.append, install_apk=True, dry_run=True)
    assert not result.success
    assert fake.calls == []  # nothing actually executed
