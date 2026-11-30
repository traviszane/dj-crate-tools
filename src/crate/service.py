"""`crate service`: keep the review app running in the background on this Mac (launchd).

`crate service install` writes one file, ~/Library/LaunchAgents/com.ocdj.crate.plist, and loads
it, so `crate app` starts at login and restarts if it stops. It still listens on 127.0.0.1 only.
`crate service uninstall` unloads it and deletes that file. Nothing else outside this folder."""

from __future__ import annotations

import os
import plistlib
import subprocess
import sys
import urllib.request
from pathlib import Path

LABEL = "com.ocdj.crate"


def plist_path(home: Path | None = None) -> Path:
    return (home or Path.home()) / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def log_path(project: Path) -> Path:
    return project / "private" / "logs" / "app.log"


def plist_data(project: Path, port: int, crate_bin: str | None = None) -> dict:
    crate_bin = crate_bin or str(Path(sys.executable).with_name("crate"))
    log = str(log_path(project))
    return {
        "Label": LABEL,
        "ProgramArguments": [crate_bin, "app", "--no-browser", "--port", str(port)],
        "WorkingDirectory": str(project),
        "RunAtLoad": True,
        "KeepAlive": True,
        "ThrottleInterval": 10,
        "ProcessType": "Interactive",
        "StandardOutPath": log,
        "StandardErrorPath": log,
    }


def _launchctl(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True, check=False)


def _domain() -> str:
    return f"gui/{os.getuid()}"


def install(project: Path, port: int = 8770, home: Path | None = None, run=_launchctl) -> Path:
    path = plist_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    log_path(project).parent.mkdir(parents=True, exist_ok=True)
    run("bootout", f"{_domain()}/{LABEL}")  # replace an older copy; fine if none is loaded
    path.write_bytes(plistlib.dumps(plist_data(project, port)))
    r = run("bootstrap", _domain(), str(path))
    if r.returncode != 0:
        raise RuntimeError(f"launchctl bootstrap failed: {(r.stderr or r.stdout).strip()}")
    return path


def uninstall(home: Path | None = None, run=_launchctl) -> bool:
    path = plist_path(home)
    run("bootout", f"{_domain()}/{LABEL}")
    if path.exists():
        path.unlink()
        return True
    return False


def is_up(port: int = 8770) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/manifest.webmanifest", timeout=2) as r:
            return r.status == 200 and b"OCDJ" in r.read()
    except OSError:
        return False


def status(port: int = 8770, home: Path | None = None) -> dict:
    return {"installed": plist_path(home).exists(), "running": is_up(port), "url": f"http://127.0.0.1:{port}/"}
