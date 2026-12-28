"""The actual provisioning state machine.

Design goals:
  * Every destructive/stateful step is logged (what ran, raw output).
  * Any package this tool disables gets re-enabled in a `finally`, even on
    exception or on the user cancelling mid-flow.
  * No branch silently gives up — every known failure mode maps to a
    human-readable explanation plus (where possible) a concrete next
    action, instead of just surfacing a raw stack trace.
  * Nothing here imports tkinter — this module is usable from a test
    suite or a future CLI with no GUI at all.
"""
from __future__ import annotations

import dataclasses
import time
from enum import Enum, auto
from typing import Callable, List, Optional

from . import adb
from .parsing import (
    AccountEntry,
    DpmFailure,
    classify_dpm_result,
    find_candidate_admin_receivers,
    find_existing_device_owner,
    lock_screen_is_secure,
    packages_to_disable_for_accounts,
    parse_accounts,
    parse_authenticators,
)
from .profiles import MdmProfile

LogFn = Callable[[str], None]


class StepOutcome(Enum):
    OK = auto()
    WARNING = auto()
    FAILED = auto()
    NEEDS_USER_DECISION = auto()


@dataclasses.dataclass
class ProvisionResult:
    success: bool
    outcome: StepOutcome
    failure: Optional[DpmFailure] = None
    message: str = ""
    # populated when failure == ACCOUNTS_PRESENT, so the GUI can offer
    # a checklist instead of guessing:
    accounts: List[AccountEntry] = dataclasses.field(default_factory=list)
    candidate_packages_to_disable: List[str] = dataclasses.field(default_factory=list)
    existing_device_owner: Optional[str] = None
    raw_output: str = ""


def _noop_log(_msg: str) -> None:
    pass


def preflight(serial: str, log: LogFn = _noop_log) -> dict:
    """Gather read-only diagnostic info before touching anything.

    Never fails the run by itself — everything here is advisory. Returns
    a dict the GUI can render as a checklist ("known", "unknown",
    "warning") rather than hard-blocking on heuristics that vary by OEM.
    """
    info: dict = {}

    state_res = adb.get_prop(serial, "ro.build.version.release")
    info["android_version"] = state_res.stdout.strip() or "unknown"
    log(f"Android version: {info['android_version']}")

    sdk_res = adb.get_prop(serial, "ro.build.version.sdk")
    info["sdk_level"] = sdk_res.stdout.strip() or "unknown"

    policy_res = adb.dumpsys_device_policy(serial)
    existing_owner = find_existing_device_owner(policy_res.combined)
    info["existing_device_owner"] = existing_owner
    if existing_owner:
        log(f"WARNING: a Device Owner is already set: {existing_owner}")
    else:
        log("No existing Device Owner detected.")

    lock_res = adb.dumpsys_lock_settings(serial)
    secure = lock_screen_is_secure(lock_res.combined)
    info["lock_screen_secure"] = secure
    if secure is True:
        log("WARNING: device appears to have a secure lock screen set. "
            "dpm set-device-owner will refuse while a PIN/pattern/password is set.")
    elif secure is None:
        log("Could not determine lock-screen state from dumpsys output "
            "(normal on some OEM builds) — if provisioning fails, check "
            "Settings > Security manually.")

    accounts_res = adb.dumpsys_account(serial)
    accounts = parse_accounts(accounts_res.combined)
    authenticators = parse_authenticators(accounts_res.combined)
    info["accounts"] = accounts
    info["authenticators"] = authenticators
    if accounts:
        names = ", ".join(f"{a.name} ({a.account_type})" for a in accounts)
        log(f"Accounts currently on device: {names}")
    else:
        log("No accounts detected on device.")

    return info


def attempt_set_device_owner(
    serial: str,
    profile: MdmProfile,
    log: LogFn = _noop_log,
) -> ProvisionResult:
    """Single bare attempt — no workarounds, no retries. Pure observation."""
    res = adb.set_device_owner(serial, profile.package, profile.admin_receiver)
    log(f"$ {' '.join(res.args)}")
    log(res.combined or "(no output)")
    failure = classify_dpm_result(res.combined, res.returncode)
    if failure == DpmFailure.SUCCESS:
        return ProvisionResult(success=True, outcome=StepOutcome.OK, raw_output=res.combined)
    return ProvisionResult(
        success=False,
        outcome=StepOutcome.FAILED,
        failure=failure,
        raw_output=res.combined,
    )


def disable_packages(serial: str, packages: List[str], log: LogFn = _noop_log) -> List[str]:
    """Disable each package; returns the list that were *actually* disabled
    (so the caller knows exactly what it's responsible for re-enabling)."""
    disabled: List[str] = []
    for pkg in packages:
        res = adb.disable_user_package(serial, pkg)
        log(f"$ {' '.join(res.args)}")
        log(res.combined or "(no output)")
        if res.ok or "new state: disabled" in res.combined.lower():
            disabled.append(pkg)
        else:
            log(f"WARNING: could not disable {pkg}; leaving it untouched.")
    return disabled


def reenable_packages(serial: str, packages: List[str], log: LogFn = _noop_log) -> None:
    for pkg in packages:
        res = adb.enable_package(serial, pkg)
        log(f"$ {' '.join(res.args)}")
        log(res.combined or "(no output)")
        if not res.ok:
            log(
                f"!! FAILED to re-enable {pkg} automatically. "
                f"Run this manually ASAP: adb -s {serial} shell pm enable {pkg}"
            )


def run_full_workflow(
    serial: str,
    profile: MdmProfile,
    log: LogFn = _noop_log,
    install_apk: bool = True,
    auto_disable_accounts: bool = True,
    packages_to_disable_override: Optional[List[str]] = None,
    dry_run: bool = False,
) -> ProvisionResult:
    """End-to-end flow with the account-preserving workaround built in.

    Guarantees: any package this call disables will be re-enabled before
    it returns (success, failure, or exception) — see the `finally` block.
    """
    disabled_this_run: List[str] = []

    def plan_only(msg: str) -> ProvisionResult:
        log(f"[DRY RUN] {msg}")
        return ProvisionResult(success=False, outcome=StepOutcome.OK, message="dry run only")

    try:
        if install_apk and profile.apk_path:
            if dry_run:
                log(f"[DRY RUN] would run: adb -s {serial} install -r {profile.apk_path}")
            else:
                res = adb.install_apk(serial, profile.apk_path)
                log(f"$ {' '.join(res.args)}")
                log(res.combined or "(no output)")
                if not res.ok:
                    return ProvisionResult(
                        success=False,
                        outcome=StepOutcome.FAILED,
                        message="APK install failed before provisioning was even attempted.",
                        raw_output=res.combined,
                    )

        if dry_run:
            return plan_only(
                f"would run: adb -s {serial} shell dpm set-device-owner {profile.component}"
            )

        first_attempt = attempt_set_device_owner(serial, profile, log)
        if first_attempt.success:
            return first_attempt

        if first_attempt.failure != DpmFailure.ACCOUNTS_PRESENT:
            # Not the account problem — surface it with whatever extra
            # context we can gather, but don't guess further.
            extra = _enrich_failure(serial, profile, first_attempt, log)
            return extra

        if not auto_disable_accounts:
            # Caller (GUI) wants to drive the account step itself —
            # hand back the account/authenticator info it needs.
            return _enrich_failure(serial, profile, first_attempt, log)

        accounts_res = adb.dumpsys_account(serial)
        accounts = parse_accounts(accounts_res.combined)
        authenticators = parse_authenticators(accounts_res.combined)
        packages = packages_to_disable_override or packages_to_disable_for_accounts(
            accounts, authenticators
        )

        if not packages:
            log(
                "Could not automatically determine which package owns the "
                "account(s) on this device. Falling back is manual: open "
                "the account-picker in this app and choose packages to "
                "disable yourself (common culprit: com.google.android.gms)."
            )
            return ProvisionResult(
                success=False,
                outcome=StepOutcome.NEEDS_USER_DECISION,
                failure=DpmFailure.ACCOUNTS_PRESENT,
                accounts=accounts,
                candidate_packages_to_disable=[],
                raw_output=first_attempt.raw_output,
            )

        log(f"Temporarily disabling to clear the accounts check: {', '.join(packages)}")
        disabled_this_run = disable_packages(serial, packages, log)

        # Give the package manager a brief moment to settle before retrying;
        # some OEM builds are measurably slow to reflect disabled state.
        time.sleep(1.0)

        second_attempt = attempt_set_device_owner(serial, profile, log)
        if second_attempt.success:
            return second_attempt

        return _enrich_failure(serial, profile, second_attempt, log)

    finally:
        if disabled_this_run:
            log("Re-enabling temporarily disabled package(s)...")
            reenable_packages(serial, disabled_this_run, log)


def _enrich_failure(
    serial: str,
    profile: MdmProfile,
    result: ProvisionResult,
    log: LogFn,
) -> ProvisionResult:
    """Attach extra diagnostic context for failure branches that benefit
    from one more read-only lookup, and write a plain-English message."""
    failure = result.failure

    if failure == DpmFailure.ACCOUNTS_PRESENT:
        accounts_res = adb.dumpsys_account(serial)
        accounts = parse_accounts(accounts_res.combined)
        authenticators = parse_authenticators(accounts_res.combined)
        candidates = packages_to_disable_for_accounts(accounts, authenticators)
        result.accounts = accounts
        result.candidate_packages_to_disable = candidates
        result.outcome = StepOutcome.NEEDS_USER_DECISION
        result.message = (
            "Still blocked by the 'accounts present' check even after the "
            "automatic workaround. Pick which package(s) to disable manually "
            "from the account list shown."
        )

    elif failure in (DpmFailure.ALREADY_HAS_DEVICE_OWNER, DpmFailure.ALREADY_HAS_DEVICE_ADMIN):
        policy_res = adb.dumpsys_device_policy(serial)
        existing = find_existing_device_owner(policy_res.combined)
        result.existing_device_owner = existing
        result.outcome = StepOutcome.NEEDS_USER_DECISION
        if existing and existing.split("/")[0] == profile.package:
            result.message = (
                f"This profile ({profile.package}) already appears to be the "
                f"Device Owner. Nothing to do — verify in the app's own console."
            )
        else:
            result.message = (
                f"Another admin is already registered"
                + (f" ({existing})" if existing else "")
                + ". A second Device Owner can't be set on top of it. Try "
                "'Attempt remove-active-admin' (only works if that admin is "
                "test-only / debuggable), or unenroll from its MDM console, "
                "or factory reset if neither is possible."
            )

    elif failure == DpmFailure.SETUP_NOT_COMPLETE:
        result.outcome = StepOutcome.NEEDS_USER_DECISION
        result.message = (
            "Device reports setup/provisioning as incomplete — common on "
            "aftermarket head units that never clear the Setup Wizard flag. "
            "Use the 'Mark setup complete' button, then retry."
        )

    elif failure == DpmFailure.COMPONENT_NOT_FOUND:
        dump_res = adb.dump_package(serial, profile.package)
        candidates = find_candidate_admin_receivers(dump_res.combined, profile.package)
        result.outcome = StepOutcome.NEEDS_USER_DECISION
        if candidates:
            result.message = (
                f"'{profile.admin_receiver}' wasn't found on the device. Candidate "
                f"receiver(s) detected instead: {', '.join(candidates)}. Update the "
                "profile and retry."
            )
        else:
            result.message = (
                f"'{profile.admin_receiver}' wasn't found, and no candidate receiver "
                f"could be detected automatically. Confirm the APK is installed "
                f"(adb -s {serial} shell pm list packages | grep {profile.package}) "
                "and double-check the receiver name from the vendor's docs."
            )

    elif failure == DpmFailure.PERMISSION_DENIAL:
        result.outcome = StepOutcome.NEEDS_USER_DECISION
        result.message = (
            "Permission denied. Some OEM builds require an 'adb root' "
            "session before dpm will accept this. Use 'Try adb root', "
            "then retry."
        )

    elif failure == DpmFailure.NOT_SYSTEM_USER:
        result.outcome = StepOutcome.NEEDS_USER_DECISION
        result.message = (
            "Device policy provisioning must run as the primary/system "
            "user. If this head unit has multiple Android users configured, "
            "switch to the primary user and retry."
        )

    else:
        result.outcome = StepOutcome.FAILED
        result.message = (
            "Unrecognized failure — see the raw log above. Common causes not "
            "covered by an automatic branch: wrong admin receiver string, "
            "APK not actually installed, or a vendor-specific restriction."
        )

    log(result.message)
    return result


def mark_setup_complete(serial: str, log: LogFn = _noop_log) -> None:
    for key, value in (("device_provisioned", "1"),):
        res = adb.put_global_setting(serial, key, value)
        log(f"$ {' '.join(res.args)}")
        log(res.combined or "(no output)")
    for key, value in (("user_setup_complete", "1"),):
        res = adb.put_secure_setting(serial, key, value)
        log(f"$ {' '.join(res.args)}")
        log(res.combined or "(no output)")


def try_adb_root(serial: str, log: LogFn = _noop_log) -> bool:
    res = adb.adb_root(serial)
    log(f"$ {' '.join(res.args)}")
    log(res.combined or "(no output)")
    time.sleep(1.5)  # adbd restarts as root; give it a moment to come back
    return "restarting adbd as root" in res.combined.lower() or res.ok


def try_remove_active_admin(
    serial: str, component_package: str, component_receiver: str, log: LogFn = _noop_log
) -> ProvisionResult:
    res = adb.remove_active_admin(serial, component_package, component_receiver)
    log(f"$ {' '.join(res.args)}")
    log(res.combined or "(no output)")
    if res.ok and "error" not in res.combined.lower():
        return ProvisionResult(success=True, outcome=StepOutcome.OK, raw_output=res.combined)
    return ProvisionResult(
        success=False,
        outcome=StepOutcome.FAILED,
        message=(
            "remove-active-admin failed — expected if that admin isn't "
            "test-only. Unenroll it from its own MDM console, or factory "
            "reset, then retry provisioning."
        ),
        raw_output=res.combined,
    )
