"""Build standalone spider-daemon binary for Tauri externalBin sidecar."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BINARIES_DIR = ROOT / "desktop" / "src-tauri" / "binaries"


def rust_target_triple() -> str:
    env_target = os.environ.get("TAURI_TARGET_TRIPLE")
    if env_target:
        return env_target
    out = subprocess.check_output(["rustc", "-vV"], text=True)
    for line in out.splitlines():
        if line.startswith("host:"):
            return line.split(":", 1)[1].strip()
    raise RuntimeError("unable to determine Rust host target triple from `rustc -vV`")


def main() -> None:
    triple = rust_target_triple()
    ext = ".exe" if sys.platform == "win32" else ""
    out_name = f"spider-daemon-{triple}{ext}"
    BINARIES_DIR.mkdir(parents=True, exist_ok=True)

    static_src = ROOT / "src" / "spider" / "static"
    sep = ";" if sys.platform == "win32" else ":"

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--onefile",
        "--noconfirm",
        "--clean",
        "--name",
        "spider-daemon",
        "--distpath",
        str(BINARIES_DIR),
        "--workpath",
        str(ROOT / "build" / "pyinstaller"),
        "--specpath",
        str(ROOT / "build"),
        "--add-data",
        f"{static_src}{sep}spider/static",
        "--collect-submodules",
        "mitmproxy",
        "--collect-data",
        "mitmproxy",
        "--collect-all",
        "mitmproxy_rs",
        "--collect-submodules",
        "uvicorn",
        "--hidden-import",
        "segno",
        str(ROOT / "scripts" / "daemon_entry.py"),
    ]
    print("Running:", " ".join(cmd))
    subprocess.run(cmd, check=True, cwd=ROOT)

    built = BINARIES_DIR / f"spider-daemon{ext}"
    target = BINARIES_DIR / out_name
    if target.exists():
        target.unlink()
    shutil.move(str(built), str(target))
    print(f"Built sidecar: {target} ({target.stat().st_size / (1024 * 1024):.1f} MiB)")


if __name__ == "__main__":
    main()
