"""Desktop folder selection for the loopback, single-user service."""

import subprocess
import sys

from fastapi import HTTPException

# No user-supplied path or name is interpolated into the native dialog scripts.
_MAC_PICKER = """
try
    return POSIX path of (choose folder)
on error number -128
    return ""
end try
"""
_TK_PICKER = """
from tkinter import Tk, filedialog
root = Tk()
root.withdraw()
root.attributes("-topmost", True)
try:
    print(filedialog.askdirectory(parent=root, mustexist=True) or "")
finally:
    root.destroy()
"""


def choose_folder() -> str | None:
    command = (
        ["/usr/bin/osascript", "-e", _MAC_PICKER]
        if sys.platform == "darwin"
        else [sys.executable, "-I", "-X", "utf8", "-c", _TK_PICKER]
    )
    try:
        result = subprocess.run(
            command, capture_output=True, encoding="utf-8", timeout=180, check=True
        )
    except (OSError, UnicodeError, subprocess.SubprocessError) as exc:
        raise HTTPException(503, "系统目录选择器不可用，请输入本地目录路径") from exc
    return result.stdout.removesuffix("\n") or None
