import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from mdm_provisioner.parsing import (
    DpmFailure,
    classify_dpm_result,
    find_candidate_admin_receivers,
    find_existing_device_owner,
    lock_screen_is_secure,
    packages_to_disable_for_accounts,
    parse_accounts,
    parse_authenticators,
)


def test_classify_success():
    assert classify_dpm_result("Success", 0) == DpmFailure.SUCCESS
    assert classify_dpm_result("", 0) == DpmFailure.SUCCESS  # silent-success OEM builds


def test_classify_accounts_present_real_world_wording():
    # Real exception text varies; these are the phrasings actually seen
    # in the wild (AOSP source + vendor forums).
    msg = (
        "java.lang.IllegalStateException: Not allowed to set the device owner "
        "because there are already some accounts on the device"
    )
    assert classify_dpm_result(msg, 1) == DpmFailure.ACCOUNTS_PRESENT


def test_classify_already_device_owner():
    msg = "java.lang.IllegalStateException: Trying to set the device owner, but device owner is already set."
    assert classify_dpm_result(msg, 1) == DpmFailure.ALREADY_HAS_DEVICE_OWNER


def test_classify_component_not_found():
    msg = "java.lang.IllegalArgumentException: Invalid component ClassNotFoundException"
    assert classify_dpm_result(msg, 1) == DpmFailure.COMPONENT_NOT_FOUND


def test_classify_unknown_failure_defaults_unknown():
    msg = "some completely novel vendor-specific error blah blah"
    assert classify_dpm_result(msg, 1) == DpmFailure.UNKNOWN


def test_parse_accounts_basic():
    dump = """
    Accounts: 2
      Account {name=someone@gmail.com, type=com.google}
      Account {name=carplay, type=com.oem.cloud}
    """
    accounts = parse_accounts(dump)
    assert len(accounts) == 2
    assert accounts[0].name == "someone@gmail.com"
    assert accounts[0].account_type == "com.google"
    assert accounts[1].account_type == "com.oem.cloud"


def test_parse_authenticators_variant_formats():
    dump = "Authenticator: type=com.google, packageName=com.google.android.gms, uid=10091"
    auths = parse_authenticators(dump)
    assert len(auths) == 1
    assert auths[0].account_type == "com.google"
    assert auths[0].package == "com.google.android.gms"


def test_packages_to_disable_prefers_detected_then_known_map():
    accounts = parse_accounts("Account {name=a@b.com, type=com.google}")
    # No authenticator info parsed -> should fall back to KNOWN_AUTHENTICATOR_PACKAGES
    pkgs = packages_to_disable_for_accounts(accounts, [])
    assert pkgs == ["com.google.android.gms"]


def test_find_existing_device_owner():
    dump = """
    Device Owner:
      admin=com.manageengine.mdm.android/com.manageengine.mdm.framework.deviceadmin.DeviceAdminMonitor
      name=
    """
    owner = find_existing_device_owner(dump)
    assert owner == "com.manageengine.mdm.android/com.manageengine.mdm.framework.deviceadmin.DeviceAdminMonitor"


def test_find_existing_device_owner_none():
    assert find_existing_device_owner("No device owner set.") is None


def test_lock_screen_secure_true_false_unknown():
    assert lock_screen_is_secure("isSecure=true") is True
    assert lock_screen_is_secure("isSecure=false") is False
    assert lock_screen_is_secure("no relevant field here") is None
