"""Session log file so a crash mid-flow still leaves a record of exactly
which packages were disabled and whether they were re-enabled."""
from __future__ import annotations

import datetime
import os


def new_log_path(base_dir: str) -> str:
    logs_dir = os.path.join(base_dir, "logs")
    os.makedirs(logs_dir, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    return os.path.join(logs_dir, f"session-{stamp}.log")


class FileLogger:
    def __init__(self, path: str):
        self.path = path
        self._fh = open(path, "a", encoding="utf-8")

    def __call__(self, msg: str) -> None:
        stamp = datetime.datetime.now().strftime("%H:%M:%S")
        line = f"[{stamp}] {msg}"
        self._fh.write(line + "\n")
        self._fh.flush()

    def close(self) -> None:
        self._fh.close()
