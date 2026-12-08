"""Native "choose a folder" dialog.

A web page cannot open Finder or File Explorer — browsers deliberately hide
real filesystem paths. But this server runs on the user's own machine, so it
can open the platform's own folder chooser and hand the path back to the page.

That matters for who uses this: photographers know their folders by sight, not
by typing `/Volumes/...` or `C:\\Users\\...`. Typing a path is the fallback,
not the main way in.

Every dialog here is opened only in response to the user pressing Browse, and
returns nothing unless they actually choose something and click Open.
"""
from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path

log = logging.getLogger("facefinder.picker")

TIMEOUT = 300          # give someone five minutes to find their folder


class PickerUnavailable(RuntimeError):
    """No native dialog on this system; the caller should fall back."""


def _run(cmd: list[str]) -> str | None:
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=TIMEOUT)
    except subprocess.TimeoutExpired:
        log.info("folder picker timed out")
        return None
    except (OSError, ValueError) as e:
        raise PickerUnavailable(str(e)) from e
    if out.returncode != 0:
        # A cancelled dialog exits non-zero on every platform; that is not an
        # error, it just means no folder was chosen.
        return None
    picked = out.stdout.strip()
    return picked or None


def _as_str(text: str) -> str:
    r"""Escape for an AppleScript string literal.

    Folder names may legitimately contain " or \, and pasting one of those in
    raw would break the script — or splice extra statements into it.
    """
    return text.replace("\\", "\\\\").replace('"', '\\"')


def _mac(prompt: str, start: str | None) -> str | None:
    # `activate` first, or the dialog opens behind the browser window.
    default = ""
    if start and Path(start).is_dir():
        default = f' default location POSIX file "{_as_str(start)}"'
    script = (
        'tell application "System Events" to activate\n'
        f'set f to choose folder with prompt "{_as_str(prompt)}"{default}\n'
        "POSIX path of f"
    )
    return _run(["osascript", "-e", script])


def _windows(prompt: str, start: str | None) -> str | None:
    # Doubling ' is how a single-quoted PowerShell literal escapes a quote.
    start_ps = (start or "").replace("'", "''")
    prompt_ps = prompt.replace("'", "''")
    # STA is required for the WinForms dialog; TopMost keeps it in front of
    # the browser instead of opening behind it.
    ps = f"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Windows.Forms | Out-Null
$d = New-Object System.Windows.Forms.FolderBrowserDialog
$d.Description = '{prompt_ps}'
$d.ShowNewFolderButton = $false
if ('{start_ps}' -ne '' -and (Test-Path -LiteralPath '{start_ps}')) {{
    $d.SelectedPath = '{start_ps}'
}}
$top = New-Object System.Windows.Forms.Form
$top.TopMost = $true
if ($d.ShowDialog($top) -eq [System.Windows.Forms.DialogResult]::OK) {{
    [Console]::Out.Write($d.SelectedPath)
}}
$top.Dispose()
"""
    exe = shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        raise PickerUnavailable("PowerShell not found")
    return _run([exe, "-NoProfile", "-NonInteractive", "-STA", "-Command", ps])


def _linux(prompt: str, start: str | None) -> str | None:
    if shutil.which("zenity"):
        cmd = ["zenity", "--file-selection", "--directory", "--title", prompt]
        if start:
            cmd += ["--filename", str(Path(start)) + os.sep]
        return _run(cmd)
    if shutil.which("kdialog"):
        return _run(["kdialog", "--getexistingdirectory", start or str(Path.home())])
    raise PickerUnavailable("install zenity or kdialog for a folder chooser")


def available() -> bool:
    """Whether a native chooser can be opened on this system."""
    if sys.platform == "darwin":
        return bool(shutil.which("osascript"))
    if os.name == "nt":
        return bool(shutil.which("powershell") or shutil.which("pwsh"))
    return bool(shutil.which("zenity") or shutil.which("kdialog"))


def choose_folder(prompt: str = "Choose your photo folder",
                  start: str | None = None) -> str | None:
    """Open the platform's folder chooser. Returns a path, or None if cancelled.

    Raises PickerUnavailable when there is no dialog to open, so the caller can
    fall back to the built-in browser rather than leaving the user stuck.
    """
    if sys.platform == "darwin":
        picked = _mac(prompt, start)
    elif os.name == "nt":
        picked = _windows(prompt, start)
    else:
        picked = _linux(prompt, start)

    if not picked:
        return None
    p = Path(picked.rstrip("\r\n")).expanduser()
    if not p.is_dir():
        log.warning("picker returned something that is not a folder: %r", picked)
        return None
    return str(p)
