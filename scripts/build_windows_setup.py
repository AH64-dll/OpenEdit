#!/usr/bin/env python3
"""Build dist/Orca-Editor-Setup-<version>.exe, the one-file Windows installer.

Wraps the ZIP made by package_rune_windows.py, so both contain identical files.
Needs makensis (NSIS 3) on PATH:

    (cd native && cargo build --locked --release --target x86_64-pc-windows-gnu)
    python3 scripts/package_rune_windows.py
    python3 scripts/build_windows_setup.py
"""
from __future__ import annotations

import argparse
import re
import shutil
import subprocess
import tempfile
import zipfile
from pathlib import Path

from package_rune_windows import DEFAULT_OUT, ROOT, load_pyproject, sha256_file, verify_bundle_zip

SCRIPT = ROOT / "scripts/rune_windows/Setup.nsi"
ICON = ROOT / "native/assets/orca.ico"
# Installed sizes measured on Windows 11. The *_REQUIRED_MB values also cover downloads being unpacked.
APP_KB, GRAPHICS_KB = 1_180_000, 430_000
REQUIRED_MB, GRAPHICS_REQUIRED_MB = 2000, 700


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--bundle", type=Path, default=DEFAULT_OUT, help="ZIP from package_rune_windows.py")
    parser.add_argument("--out", type=Path, help="Output .exe path")
    args = parser.parse_args()
    makensis = shutil.which("makensis")
    if not makensis:
        raise SystemExit("makensis is required. Install the nsis package.")
    project = load_pyproject()["project"]
    version = str(project["version"])
    install_dir = version.replace("+", "-")
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)\+orca\.rune\.(\d+)", version)
    if not match:
        raise SystemExit(f"Unexpected version: {version}")
    if ".".join(match.groups()) not in (ROOT / "native/assets/orca.rc").read_text(encoding="utf-8"):
        raise SystemExit("Update the version in native/assets/orca.rc")
    # A stale ZIP from an earlier version or build must not end up inside a new setup.
    wheel = f"open_edit-{version}-py3-none-any.whl"
    verify_bundle_zip(args.bundle.resolve(), expected_version=version, expected_install_dir=install_dir,
                      expected_projects_dir=f"Projects-{install_dir}", expected_wheel_name=wheel)
    out = (args.out or ROOT / f"dist/Orca-Editor-Setup-{install_dir}.exe").resolve()
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="orca-setup-") as folder:
        bundle, built = Path(folder) / "bundle", Path(folder) / out.name
        with zipfile.ZipFile(args.bundle) as archive:
            archive.extractall(bundle)
        defines = {
            "VERSION": version, "VERSION_NUMERIC": ".".join(match.groups()), "INSTALL_DIR": install_dir,
            "BUNDLE": bundle, "ICON": ICON, "OUTFILE": built,
            "APP_KB": APP_KB, "GRAPHICS_KB": GRAPHICS_KB, "REQUIRED_MB": REQUIRED_MB,
            "GRAPHICS_REQUIRED_MB": GRAPHICS_REQUIRED_MB,
        }
        subprocess.run([makensis, "-V2", "-WX", *(f"-D{k}={v}" for k, v in defines.items()), str(SCRIPT)], check=True)
        shutil.copyfile(built, out)
    digest = sha256_file(out)
    out.with_name(out.name + ".sha256").write_text(f"{digest}  {out.name}\n", encoding="utf-8")
    print(f"{out}\n{out.stat().st_size / 1e6:.1f} MB  sha256 {digest}")


if __name__ == "__main__":
    main()
