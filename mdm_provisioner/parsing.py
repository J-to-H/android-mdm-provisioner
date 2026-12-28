"""Pure text-parsing helpers — no subprocess calls, no GUI.

Kept separate from adb.py / workflow.py so these can be unit tested
against captured `adb`/`dumpsys` output without a real device.
"""
from __future__ import annotations

import dataclasses
import re
from enum import Enum, auto
from typing import List, Optional


# ---------------------------------------------------------------------------
# dpm set-device-owner failure classification
# ---------------------------------------------------------------------------

class DpmFailure(Enum):
    SUCCESS = auto()
    ACCOUNTS_PRESENT = auto()
    ALREADY_HAS_DEVICE_OWNER = auto()
    ALREADY_HAS_DEVICE_ADMIN = auto()
    SETUP_NOT_COMPLETE = auto()
    COMPONENT_NOT_FOUND = auto()
    PERMISSION_DENIAL = auto()
    NOT_SYSTEM_USER = auto()
    UNKNOWN = auto()


# Order matters: more specific patterns first. Every pattern is matched
# case-insensitively against the combined stdout+stderr of the attempt.
_PATTERNS: List[tuple] = [
    (DpmFailure.ACCOUNTS_PRESENT, re.compile(
        r"accounts?\s+(are\s+)?(already\s+)?(on|present)|"
        r"set-device-owner can only be called|"
        r"already some accounts|existing accounts",
        re.I)),
    (DpmFailure.ALREADY_HAS_DEVICE_OWNER, re.compile(
        r"already (a |an )?(active )?device owner|device owner (is )?already set",
        re.I)),
    (DpmFailure.ALREADY_HAS_DEVICE_ADMIN, re.compile(
        r"already (an )?(active )?(device )?admin",
        re.I)),
    (DpmFailure.SETUP_NOT_COMPLETE, re.compile(
        r"user setup (is )?not complete|device not provisioned|"
        r"not allowed to add managed profile|setup wizard",
        re.I)),
    (DpmFailure.COMPONENT_NOT_FOUND, re.compile(
        r"classnotfoundexception|component.*not found|"
        r"unknown component|not installed for user|"
        r"nameNotFoundException",
        re.I)),
    (DpmFailure.PERMISSION_DENIAL, re.compile(
        r"permission denial|securityexception.*permission|"
        r"neither user \d+ nor current process",
        re.I)),
    (DpmFailure.NOT_SYSTEM_USER, re.compile(
        r"not (the )?system user|non-system user|secondary user",
        re.I)),
]


def classify_dpm_result(combined_output: str, returncode: int) -> DpmFailure:
    """Classify the output of `dpm set-device-owner`.

    `combined_output` should be stdout + "\\n" + stderr from the attempt.
    """
    text = combined_output.strip()
    if returncode == 0 and re.search(r"\bsuccess\b", text, re.I):
        return DpmFailure.SUCCESS
    # Some OEM builds print nothing but exit 0 on success and non-zero
    # otherwise, so fall back to that when there's no textual match.
    for failure, pattern in _PATTERNS:
        if pattern.search(text):
            return failure
    if returncode == 0:
        return DpmFailure.SUCCESS
    return DpmFailure.UNKNOWN


# ---------------------------------------------------------------------------
# `dumpsys account` parsing
# ---------------------------------------------------------------------------

@dataclasses.dataclass
class AccountEntry:
    name: str
    account_type: str


@dataclasses.dataclass
class AuthenticatorEntry:
    account_type: str
    package: str


_ACCOUNT_LINE = re.compile(
    r"Account\s*\{\s*name\s*=\s*(?P<name>[^,}]*),?\s*type\s*=\s*(?P<type>[^,}]*)",
    re.I,
)

# Matches lines like:
#   Authenticator: com.google, packageName=com.google.android.gms, ...
#   type=com.google, compName=com.google.android.gms/.auth.GoogleAuthenticator
_AUTH_LINE = re.compile(
    r"(authenticator\s*[:=]\s*)?type\s*=\s*(?P<type>[\w.\-]+)[^\n]*?"
    r"(packageName|compName)\s*=\s*(?P<pkg>[\w.\-]+)",
    re.I,
)


def parse_accounts(dumpsys_account_output: str) -> List[AccountEntry]:
    accounts = []
    for m in _ACCOUNT_LINE.finditer(dumpsys_account_output):
        name = m.group("name").strip()
        acc_type = m.group("type").strip()
        if acc_type:
            accounts.append(AccountEntry(name=name, account_type=acc_type))
    return accounts


def parse_authenticators(dumpsys_account_output: str) -> List[AuthenticatorEntry]:
    auths = []
    for m in _AUTH_LINE.finditer(dumpsys_account_output):
        auths.append(AuthenticatorEntry(account_type=m.group("type"), package=m.group("pkg")))
    return auths


# Well-known fallback map for the overwhelming majority of real-world
# devices, used when `dumpsys account`'s authenticator section can't be
# parsed (format varies a lot across OEM/AOSP versions).
KNOWN_AUTHENTICATOR_PACKAGES = {
    "com.google": "com.google.android.gms",
}


def packages_to_disable_for_accounts(
    accounts: List[AccountEntry],
    authenticators: List[AuthenticatorEntry],
) -> List[str]:
    """Best-effort: map each distinct account type to an owning package."""
    by_type = {a.account_type: a.package for a in authenticators}
    packages = set()
    for acc in accounts:
        pkg = by_type.get(acc.account_type) or KNOWN_AUTHENTICATOR_PACKAGES.get(acc.account_type)
        if pkg:
            packages.add(pkg)
    return sorted(packages)


# ---------------------------------------------------------------------------
# `dumpsys device_policy` parsing
# ---------------------------------------------------------------------------

_DEVICE_OWNER_BLOCK = re.compile(
    r"Device Owner[^\n]*\n(?P<body>(?:.*\n)*?)(?=\n\S|\Z)", re.I
)
_ADMIN_COMPONENT = re.compile(r"admin\s*=\s*(?P<comp>[\w.\-]+/[\w.\-]+)", re.I)


def find_existing_device_owner(dumpsys_device_policy_output: str) -> Optional[str]:
    """Return the existing Device Owner component (pkg/receiver), if any."""
    text = dumpsys_device_policy_output
    m = _ADMIN_COMPONENT.search(text)
    if m:
        return m.group("comp")
    return None


# ---------------------------------------------------------------------------
# `dumpsys lock_settings` parsing (best-effort / heuristic)
# ---------------------------------------------------------------------------

def lock_screen_is_secure(dumpsys_lock_settings_output: str) -> Optional[bool]:
    """Returns True/False, or None if it couldn't be determined.

    The exact wording/field name has changed across Android versions, so
    this is intentionally conservative: it only answers True/False when it
    finds an explicit `isSecure` style field, otherwise None ("unknown"),
    and the caller should treat None as "ask the user to check manually."
    """
    m = re.search(r"isSecure\s*=\s*(true|false)", dumpsys_lock_settings_output, re.I)
    if m:
        return m.group(1).lower() == "true"
    return None


# ---------------------------------------------------------------------------
# APK manifest receiver discovery (from `dumpsys package <pkg>` output)
# ---------------------------------------------------------------------------

_RECEIVER_LINE = re.compile(
    r"(?P<pkg>[\w.\-]+)/(?P<cls>\.[\w.\-]+|\w[\w.\-]*)\s+filter",
    re.I,
)


def find_candidate_admin_receivers(dumpsys_package_output: str, package: str) -> List[str]:
    """Look for BIND_DEVICE_ADMIN-permission receivers belonging to `package`.

    This is a heuristic over `dumpsys package <pkg>` text (not a manifest
    parser) — it flags any exported receiver string under a "Receiver
    Resolver Table" / "DEVICE_ADMIN" section so the GUI can offer it as a
    one-click choice instead of the user typing it by hand.
    """
    candidates = set()
    lines = dumpsys_package_output.splitlines()
    near_admin_hint = False
    for line in lines:
        if "DEVICE_ADMIN" in line or "BIND_DEVICE_ADMIN" in line:
            near_admin_hint = True
            continue
        m = _RECEIVER_LINE.search(line)
        if m and m.group("pkg") == package:
            cls = m.group("cls")
            if not cls.startswith("."):
                cls = "." + cls.split(".")[-1] if "." not in cls else cls
            candidates.add(cls if cls.startswith(".") else f".{cls}")
        if near_admin_hint and line.strip() == "":
            near_admin_hint = False
    return sorted(candidates)
