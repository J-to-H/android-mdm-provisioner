"""Load/save the user's list of MDM profiles (which APK, which component).

Stored as plain JSON next to the app so it's easy to hand-edit, back up,
or sync across machines yourself.
"""
from __future__ import annotations

import dataclasses
import json
import os
from typing import List, Optional

DEFAULT_PROFILES_FILENAME = "profiles.json"


@dataclasses.dataclass
class MdmProfile:
    name: str
    package: str
    admin_receiver: str  # e.g. ".DeviceAdminReceiver" or full "pkg.Class"
    apk_path: str = ""  # optional; leave blank if you install it yourself first
    notes: str = ""

    @property
    def component(self) -> str:
        receiver = self.admin_receiver
        if receiver.startswith("."):
            return f"{self.package}/{receiver}"
        if "/" in receiver:
            return receiver  # already a full pkg/receiver string
        return f"{self.package}/{receiver}"

    def to_dict(self) -> dict:
        return dataclasses.asdict(self)

    @staticmethod
    def from_dict(d: dict) -> "MdmProfile":
        return MdmProfile(
            name=d.get("name", "Unnamed profile"),
            package=d.get("package", ""),
            admin_receiver=d.get("admin_receiver", ""),
            apk_path=d.get("apk_path", ""),
            notes=d.get("notes", ""),
        )


DEFAULT_PROFILES: List[MdmProfile] = [
    MdmProfile(
        name="ManageEngine MDM",
        package="com.manageengine.mdm.android",
        admin_receiver="com.manageengine.mdm.framework.deviceadmin.DeviceAdminMonitor",
        apk_path="",
        notes=(
            "Known-good package/receiver pair confirmed on ManageEngine's own "
            "community forum. Install the matching MDMAndroidAgent.apk from "
            "your MDM console (ADB enrollment download link) before running "
            "this profile."
        ),
    ),
    MdmProfile(
        name="Custom / one-off",
        package="",
        admin_receiver="",
        apk_path="",
        notes="Fill in package + admin receiver manually, or use 'Detect receiver from APK'.",
    ),
]


def profiles_path(base_dir: Optional[str] = None) -> str:
    base_dir = base_dir or os.path.dirname(os.path.abspath(__file__))
    return os.path.join(os.path.dirname(base_dir), DEFAULT_PROFILES_FILENAME)


def load_profiles(path: Optional[str] = None) -> List[MdmProfile]:
    path = path or profiles_path()
    if not os.path.exists(path):
        save_profiles(DEFAULT_PROFILES, path)
        return list(DEFAULT_PROFILES)
    with open(path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    return [MdmProfile.from_dict(d) for d in raw]


def save_profiles(profiles: List[MdmProfile], path: Optional[str] = None) -> None:
    path = path or profiles_path()
    with open(path, "w", encoding="utf-8") as f:
        json.dump([p.to_dict() for p in profiles], f, indent=2)
