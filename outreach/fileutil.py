"""Small, safe file writes for the app's JSON and CSV records."""
from __future__ import annotations

import os
import time
from pathlib import Path


def replace_with_retry(src: Path, dst: Path, attempts: int = 6) -> None:
    """os.replace, retried briefly: on Windows a reader (antivirus, OneDrive, a status poll) can hold the target."""
    for i in range(attempts):
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            if i == attempts - 1:
                raise
            time.sleep(0.2 * (i + 1))


def write_text_atomic(path: Path, text: str) -> None:
    """Writes to a temp file next to `path`, then swaps it in, so a crash never leaves half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="")
    replace_with_retry(tmp, path)
