#!/usr/bin/env python3
"""Repeatable Windows x64 release bundler for Orca Editor (Rune native GUI).

Builds dist/Orca-Editor-Rune-Windows-x64.zip without modifying the original
root installer files, running cargo, or touching the repository's .venv.
"""
from __future__ import annotations

import argparse
import ast
import base64
import csv
import hashlib
import io
import json
import os
import re
import shutil
import struct
import subprocess
import tempfile
import tomllib
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
TEMPLATE_DIR = Path(__file__).resolve().parent / "rune_windows"
DEFAULT_EXE = ROOT / "native/target/x86_64-pc-windows-gnu/release/orca-editor.exe"
DEFAULT_OUT = ROOT / "dist/Orca-Editor-Rune-Windows-x64.zip"

REUSED_ROOT_FILES = (
    "Enable-Graphics.cmd",
    "Env-Tools.ps1",
    "Install-Orca.cmd",
    "LICENSE",
    "Provision-Tools.ps1",
    "Start-Orca.cmd",
    "Uninstall-Orca.cmd",
    "docs/REMOTION_LICENSE.md",
    "docs/RUNTIME_LICENSES.md",
    "requirements/windows-cp312-x64.lock",
    "scripts/bootstrap_runtime.py",
    "scripts/prepare_starter.py",
    "scripts/runtime-downloads.json",
)

EXPECTED_CMD_TARGETS = {
    "Install-Orca.cmd": "Install-Orca.ps1",
    "Start-Orca.cmd": "Start-Orca.ps1",
    "Uninstall-Orca.cmd": "Uninstall-Orca.ps1",
    "Enable-Graphics.cmd": "Install-Orca.ps1",
}

FORBIDDEN_START_PATTERNS = (
    r"open_edit\.cli\s+serve",
    r"\bUvicorn\b",
    r"\b8766\b",
    r"http://127\.0\.0\.1",
    r"OPEN_EDIT_SERVE_",
)

NON_SYSTEM_DLL_PREFIXES = (
    "libgcc",
    "libstdc++",
    "libwinpthread",
    "libc++",
    "libunwind",
)

ZIP_TIMESTAMP = (2026, 1, 1, 0, 0, 0)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def normalize_pkg_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def load_pyproject() -> dict:
    with (ROOT / "pyproject.toml").open("rb") as fh:
        return tomllib.load(fh)


def parse_rune_pin() -> str:
    cargo_toml = ROOT / "native/Cargo.toml"
    with cargo_toml.open("rb") as fh:
        data = tomllib.load(fh)
    rune = data.get("dependencies", {}).get("rune")
    if not isinstance(rune, dict) or "rev" not in rune:
        raise RuntimeError(f"Expected pinned git rev for 'rune' in {cargo_toml}")
    rev = str(rune["rev"]).strip()
    if not re.fullmatch(r"[0-9a-fA-F]{7,40}", rev):
        raise RuntimeError(f"Invalid rune git rev in {cargo_toml}: {rev!r}")
    cargo_lock = ROOT / "native/Cargo.lock"
    if cargo_lock.is_file():
        lock_text = cargo_lock.read_text(encoding="utf-8")
        if rev not in lock_text:
            raise RuntimeError(
                f"Rune rev {rev} from Cargo.toml not found in {cargo_lock}"
            )
    return rev


def find_rune_checkout(rev: str, override: Path | None) -> Path:
    if override is not None:
        candidate = override.expanduser().resolve()
        if not candidate.is_dir():
            raise RuntimeError(f"Specified --rune-checkout does not exist: {candidate}")
        return candidate

    cargo_home = Path(os.environ.get("CARGO_HOME", Path.home() / ".cargo"))
    checkouts_dir = cargo_home / "git/checkouts"
    if not checkouts_dir.is_dir():
        raise RuntimeError(f"Cargo git checkouts directory not found: {checkouts_dir}")

    matches: list[Path] = []
    for repo in sorted(checkouts_dir.glob("rune-*")):
        if not repo.is_dir():
            continue
        for rev_dir in sorted(repo.iterdir()):
            if not rev_dir.is_dir():
                continue
            if rev.startswith(rev_dir.name) or rev_dir.name.startswith(rev[:7]):
                matches.append(rev_dir)

    if not matches:
        raise RuntimeError(
            f"Could not find pinned Rune checkout for rev {rev} under {checkouts_dir}. "
            "Pass --rune-checkout explicitly."
        )
    return matches[0]


def verify_rune_checkout(checkout: Path, rev: str) -> dict[str, Path]:
    required = {
        "docs/RUNE_LICENSE.txt": checkout / "LICENSE",
        "docs/RUNE_THIRD_PARTY_NOTICES.md": checkout / "THIRD_PARTY_NOTICES.md",
        "docs/RUNE_WIN32_LICENSE-MIT.txt": checkout / "crates/rune-win32/LICENSE-MIT",
    }
    for rel, path in required.items():
        if not path.is_file():
            raise RuntimeError(f"Missing Rune notice file for {rel}: {path}")
    git_head = subprocess.run(
        ["git", "-C", str(checkout), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=False,
    )
    if git_head.returncode == 0:
        actual = git_head.stdout.strip()
        if not actual.startswith(rev) and not rev.startswith(actual):
            raise RuntimeError(
                f"Rune checkout HEAD {actual} does not match pinned rev {rev}"
            )
    return required


def inspect_pe(exe_path: Path) -> dict:
    if not exe_path.is_file():
        raise RuntimeError(f"Native executable not found: {exe_path}")
    data = exe_path.read_bytes()
    if len(data) < 0x100 or data[:2] != b"MZ":
        raise RuntimeError(f"Not a valid PE/MZ executable: {exe_path}")
    e_lfanew = struct.unpack_from("<I", data, 0x3C)[0]
    if e_lfanew + 24 > len(data) or data[e_lfanew : e_lfanew + 4] != b"PE\x00\x00":
        raise RuntimeError(f"Invalid PE signature in {exe_path}")
    machine, num_sections, _, _, _, opt_header_size, _ = struct.unpack_from(
        "<HHIIIHH", data, e_lfanew + 4
    )
    if machine != 0x8664:
        raise RuntimeError(
            f"Expected AMD64 (0x8664) executable, got 0x{machine:04x}"
        )
    opt_off = e_lfanew + 24
    if opt_header_size < 72 or opt_off + 72 > len(data):
        raise RuntimeError("Truncated PE optional header")
    magic = struct.unpack_from("<H", data, opt_off)[0]
    if magic != 0x020B:
        raise RuntimeError(f"Expected PE32+ (0x020B) header, got 0x{magic:04x}")
    subsystem = struct.unpack_from("<H", data, opt_off + 68)[0]
    if subsystem != 2:
        raise RuntimeError(
            f"Expected Windows GUI subsystem (2), got {subsystem} (console?)"
        )

    dlls: list[str] = []
    objdump = shutil.which("x86_64-w64-mingw32-objdump") or shutil.which("objdump")
    if objdump:
        proc = subprocess.run(
            [objdump, "-p", str(exe_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            dlls = re.findall(r"^\s*DLL Name:\s*(.+?)\s*$", proc.stdout, re.MULTILINE)
            bad_dlls = [
                d
                for d in dlls
                if d.lower().startswith(NON_SYSTEM_DLL_PREFIXES)
            ]
            if bad_dlls:
                raise RuntimeError(
                    f"Unexpected non-system runtime DLL imports in {exe_path}: {bad_dlls}"
                )

    return {
        "machine": "AMD64 (0x8664)",
        "format": "PE32+ (0x020B)",
        "subsystem": "Windows GUI (2)",
        "sections": num_sections,
        "size": len(data),
        "sha256": sha256_bytes(data),
        "imported_dlls": dlls,
    }


def parse_lock_packages(lock_path: Path) -> dict[str, tuple[str, str]]:
    packages: dict[str, tuple[str, str]] = {}
    for lineno, raw in enumerate(
        lock_path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = re.fullmatch(
            r"([A-Za-z0-9._-]+)==([^\s]+)\s+--hash=sha256:([0-9a-fA-F]{64})", line
        )
        if not m:
            raise RuntimeError(f"Unrecognized lock entry at {lock_path}:{lineno}: {line}")
        name, ver, digest = m.groups()
        packages[normalize_pkg_name(name)] = (ver, digest.lower())
    if not packages:
        raise RuntimeError(f"Lock file contains no packages: {lock_path}")
    return packages


def verify_reused_scripts() -> None:
    for rel in ("scripts/bootstrap_runtime.py", "scripts/prepare_starter.py"):
        path = ROOT / rel
        ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    manifest_path = ROOT / "scripts/runtime-downloads.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    for key in ("node", "media"):
        spec = manifest.get(key, {}).get("windows-x64")
        if not isinstance(spec, dict):
            raise RuntimeError(f"Missing windows-x64 spec for '{key}' in {manifest_path}")
        if not re.fullmatch(r"[0-9a-fA-F]{64}", spec.get("sha256", "")):
            raise RuntimeError(f"Invalid sha256 for '{key}.windows-x64' in {manifest_path}")
        if not spec.get("url", "").startswith("https://"):
            raise RuntimeError(f"Expected https URL for '{key}.windows-x64' in {manifest_path}")


def build_wheel(out_dir: Path, expected_wheel_name: str) -> Path:
    uv = shutil.which("uv")
    if not uv:
        raise RuntimeError("uv is required on PATH to build the wheel via `uv build --wheel`")
    cmd = [uv, "build", "--wheel", "--out-dir", str(out_dir), str(ROOT)]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            f"`uv build --wheel` failed (exit {proc.returncode}):\n{proc.stdout}\n{proc.stderr}"
        )
    wheels = sorted(out_dir.glob("*.whl"))
    if len(wheels) != 1:
        raise RuntimeError(f"Expected exactly 1 wheel in {out_dir}, got {wheels}")
    wheel = wheels[0]
    if wheel.name != expected_wheel_name:
        raise RuntimeError(
            f"Built wheel name mismatch: expected {expected_wheel_name}, got {wheel.name}"
        )
    return wheel


def verify_wheel(
    wheel: Path,
    expected_version: str,
    license_files: list[str],
    lock_packages: dict[str, tuple[str, str]],
) -> dict:
    with zipfile.ZipFile(wheel, "r") as zf:
        bad = zf.testzip()
        if bad is not None:
            raise RuntimeError(f"Corrupt entry in wheel {wheel}: {bad}")
        names = set(zf.namelist())
        record_candidates = [n for n in names if n.endswith(".dist-info/RECORD")]
        if len(record_candidates) != 1:
            raise RuntimeError(f"Expected 1 RECORD in wheel, got {record_candidates}")
        record_name = record_candidates[0]
        dist_info = record_name.rsplit("/", 1)[0]

        metadata_text = zf.read(f"{dist_info}/METADATA").decode("utf-8")
        ver_match = re.search(r"^Version:\s*(.+?)\s*$", metadata_text, re.MULTILINE)
        if not ver_match or ver_match.group(1) != expected_version:
            raise RuntimeError(
                f"Wheel METADATA version mismatch: expected {expected_version}, "
                f"got {ver_match.group(1) if ver_match else None}"
            )

        # Verify RECORD hashes & sizes for all non-RECORD files.
        record_text = zf.read(record_name).decode("utf-8")
        recorded: set[str] = set()
        record_count = 0
        for row in csv.reader(io.StringIO(record_text)):
            if not row:
                continue
            entry, digest_spec, size_spec = row
            record_count += 1
            recorded.add(entry)
            if entry not in names:
                raise RuntimeError(f"RECORD lists missing wheel entry: {entry}")
            if entry == record_name:
                continue
            data = zf.read(entry)
            if int(size_spec) != len(data):
                raise RuntimeError(f"Wheel size mismatch for {entry}")
            expected_digest = (
                "sha256="
                + base64.urlsafe_b64encode(hashlib.sha256(data).digest())
                .rstrip(b"=")
                .decode("ascii")
            )
            if digest_spec != expected_digest:
                raise RuntimeError(f"Wheel RECORD hash mismatch for {entry}")
        extra = names - recorded
        if extra:
            raise RuntimeError(f"Unlisted files in wheel not in RECORD: {sorted(extra)}")

        for required in ("open_edit/desktop.py", "open_edit/runtime.py"):
            if required not in names:
                raise RuntimeError(f"Wheel missing required module: {required}")
        desktop_src = zf.read("open_edit/desktop.py").decode("utf-8")
        if "open_edit.runtime" not in desktop_src or "activate" not in desktop_src:
            raise RuntimeError("open_edit/desktop.py does not activate open_edit.runtime")
        runtime_src = zf.read("open_edit/runtime.py").decode("utf-8")
        if "def activate(" not in runtime_src:
            raise RuntimeError("open_edit/runtime.py missing activate()")

        for lf in license_files:
            lf_name = Path(lf).name
            if not any(n.startswith(f"{dist_info}/licenses/") and n.endswith(lf_name) for n in names):
                raise RuntimeError(f"Wheel missing license file {lf} under {dist_info}/licenses/")

        # Check non-extra Requires-Dist are covered by the Windows CP312 lock.
        missing_deps: list[str] = []
        for req_line in re.findall(r"^Requires-Dist:\s*(.+?)\s*$", metadata_text, re.MULTILINE):
            if ";" in req_line and "extra ==" in req_line:
                continue
            pkg_match = re.match(r"([A-Za-z0-9._-]+)", req_line)
            if not pkg_match:
                continue
            pkg = normalize_pkg_name(pkg_match.group(1))
            if pkg not in lock_packages:
                missing_deps.append(req_line)
        if missing_deps:
            raise RuntimeError(
                f"Wheel core dependencies missing from windows-cp312-x64.lock: {missing_deps}"
            )

    return {
        "name": wheel.name,
        "size": wheel.stat().st_size,
        "sha256": sha256_file(wheel),
        "record_entries": record_count,
    }


def check_ps_syntax_balance(text: str, filename: str) -> None:
    stack: list[str] = []
    pairs = {"{": "}", "(": ")", "[": "]"}
    closing = {v: k for k, v in pairs.items()}
    in_single = False
    in_double = False
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if in_single:
            if ch == "'":
                if i + 1 < n and text[i + 1] == "'":
                    i += 2
                    continue
                in_single = False
            i += 1
            continue
        if in_double:
            if ch == "`" and i + 1 < n:
                i += 2
                continue
            if ch == '"':
                in_double = False
            i += 1
            continue
        if ch == "#":
            while i < n and text[i] != "\n":
                i += 1
            continue
        if ch == "'":
            in_single = True
        elif ch == '"':
            in_double = True
        elif ch in pairs:
            stack.append(ch)
        elif ch in closing:
            if not stack or stack[-1] != closing[ch]:
                raise RuntimeError(f"Unbalanced '{ch}' in {filename} at offset {i}")
            stack.pop()
        i += 1
    if in_single or in_double or stack:
        raise RuntimeError(
            f"Unclosed quote or delimiter in {filename}: stack={stack}, single={in_single}, double={in_double}"
        )


def render_template(name: str, values: dict[str, str], crlf: bool) -> bytes:
    src = TEMPLATE_DIR / name
    text = src.read_text(encoding="utf-8")
    for k, v in values.items():
        text = text.replace(f"{{{{{k}}}}}", v)
    leftover = re.findall(r"\{\{[A-Z0-9_]+\}\}", text)
    if leftover:
        raise RuntimeError(f"Unresolved template placeholders in {name}: {leftover}")
    if "1.4.0" in text:
        raise RuntimeError(f"Stale 1.4.0 reference found in rendered {name}")
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    if name.endswith(".ps1.in"):
        check_ps_syntax_balance(normalized, name)
    if crlf:
        normalized = normalized.replace("\n", "\r\n")
    return normalized.encode("utf-8")


def write_packaging_notes(
    *,
    version: str,
    install_dir: str,
    projects_dir: str,
    rune_rev: str,
    pe_info: dict,
    wheel_info: dict,
    lock_count: int,
) -> bytes:
    dll_lines = (
        "\n".join(f"  - `{d}`" for d in pe_info["imported_dlls"])
        if pe_info["imported_dlls"]
        else "  - (objdump not available during bundling)"
    )
    text = f"""# Packaging notes | Orca Editor {version} (Rune native GUI)

This bundle was built by `scripts/package_rune_windows.py` on Linux.
**No Windows installation, PowerShell execution, GUI rendering, codec playback, or export test was run during packaging.**

## Build identity

- Version (PEP 440 / wheel): `{version}`
- Install directory: `%LOCALAPPDATA%\\OrcaEditor\\{install_dir}`
- Default projects root: `%LOCALAPPDATA%\\OrcaEditor\\{projects_dir}`
- Pinned Rune git commit: `{rune_rev}`

## Native GUI executable (`OrcaEditor.exe`)

- Format: {pe_info['format']}, {pe_info['machine']}, {pe_info['subsystem']}, {pe_info['sections']} sections
- Size: {pe_info['size']} bytes
- SHA-256: `{pe_info['sha256']}`
- Imported DLLs checked (no MinGW runtime DLLs detected):
{dll_lines}

## Python wheel (`wheels/{wheel_info['name']}`)

- Built via: `uv build --wheel` from `pyproject.toml`
- Size: {wheel_info['size']} bytes
- SHA-256: `{wheel_info['sha256']}`
- Verified `RECORD` entries: {wheel_info['record_entries']}
- Windows CPython 3.12 x64 lock entries: {lock_count} (`requirements/windows-cp312-x64.lock`)

## Licenses bundled

- `LICENSE` (Orca Editor / open-edit, MIT)
- `docs/RUNE_LICENSE.txt` (Rune, MIT)
- `docs/RUNE_THIRD_PARTY_NOTICES.md` (Rune third-party notices)
- `docs/RUNE_WIN32_LICENSE-MIT.txt` (Rune Win32 bindings, MIT)
- `docs/DIFFUSION_VENDOR_MPL-2.0.txt` (Vendored Diffusion worker, MPL-2.0)
- `docs/OPEN_EDIT_SANS_OFL-1.1.txt` (OpenEdit Sans font, SIL OFL-1.1)
- `docs/RUNTIME_LICENSES.md` (Downloaded upstream runtimes: Node.js, Shotcut, MLT, FFmpeg)
- `docs/REMOTION_LICENSE.md` (Optional Remotion licensing terms)
"""
    return text.encode("utf-8")


def write_zip_from_dir(stage: Path, out_zip: Path) -> None:
    out_zip.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=out_zip.parent, prefix=out_zip.name + ".", suffix=".tmp")
    os.close(fd)
    tmp_zip = Path(tmp_name)
    try:
        files = sorted(p for p in stage.rglob("*") if p.is_file())
        with zipfile.ZipFile(tmp_zip, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for path in files:
                rel = path.relative_to(stage).as_posix()
                info = zipfile.ZipInfo(rel, date_time=ZIP_TIMESTAMP)
                info.compress_type = zipfile.ZIP_DEFLATED
                mode = 0o755 if path.suffix.lower() in (".exe", ".cmd", ".ps1") else 0o644
                info.external_attr = (0o100000 | mode) << 16
                zf.writestr(info, path.read_bytes())
        os.chmod(tmp_zip, 0o644)
        tmp_zip.replace(out_zip)
    except Exception:
        tmp_zip.unlink(missing_ok=True)
        raise


def verify_bundle_zip(
    zip_path: Path,
    *,
    expected_version: str,
    expected_install_dir: str,
    expected_projects_dir: str,
    expected_wheel_name: str,
    expected_exe_sha256: str | None = None,
) -> dict:
    required_entries = {
        "Enable-Graphics.cmd",
        "Env-Tools.ps1",
        "Install-Orca.cmd",
        "Install-Orca.ps1",
        "LICENSE",
        "MANIFEST.sha256",
        "OrcaEditor.exe",
        "Provision-Tools.ps1",
        "START-HERE.md",
        "Start-Orca.cmd",
        "Start-Orca.ps1",
        "Uninstall-Orca.cmd",
        "Uninstall-Orca.ps1",
        "docs/DIFFUSION_VENDOR_MPL-2.0.txt",
        "docs/OPEN_EDIT_SANS_OFL-1.1.txt",
        "docs/PACKAGING-NOTES.md",
        "docs/REMOTION_LICENSE.md",
        "docs/RUNE_LICENSE.txt",
        "docs/RUNE_THIRD_PARTY_NOTICES.md",
        "docs/RUNE_WIN32_LICENSE-MIT.txt",
        "docs/RUNTIME_LICENSES.md",
        "requirements/windows-cp312-x64.lock",
        "scripts/bootstrap_runtime.py",
        "scripts/prepare_starter.py",
        "scripts/runtime-downloads.json",
        "wheels/SHA256.txt",
        f"wheels/{expected_wheel_name}",
    }

    with zipfile.ZipFile(zip_path, "r") as zf:
        bad = zf.testzip()
        if bad is not None:
            raise RuntimeError(f"ZIP CRC error on {bad}")
        entries = set(zf.namelist())
        missing = sorted(required_entries - entries)
        if missing:
            raise RuntimeError(f"Bundle ZIP missing required files: {missing}")
        forbidden = sorted(
            e
            for e in entries
            if e.startswith(("launcher-source/", ".venv/", "__pycache__/"))
            or e.endswith(("keys.json", ".pyc", ".db"))
            or "1.4.0" in e
        )
        if forbidden:
            raise RuntimeError(f"Bundle ZIP contains unexpected files: {forbidden}")

        # Verify MANIFEST.sha256 exhaustively.
        manifest_lines = zf.read("MANIFEST.sha256").decode("utf-8").splitlines()
        manifest: dict[str, str] = {}
        for line in manifest_lines:
            m = re.fullmatch(r"([0-9a-f]{64})  (.+)", line)
            if not m:
                raise RuntimeError(f"Malformed MANIFEST.sha256 line: {line!r}")
            manifest[m.group(2)] = m.group(1)
        expected_manifest_files = entries - {"MANIFEST.sha256"}
        if set(manifest) != expected_manifest_files:
            raise RuntimeError(
                f"MANIFEST.sha256 mismatch: missing={sorted(expected_manifest_files - set(manifest))}, "
                f"extra={sorted(set(manifest) - expected_manifest_files)}"
            )
        for rel, expected_hash in sorted(manifest.items()):
            actual_hash = sha256_bytes(zf.read(rel))
            if actual_hash != expected_hash:
                raise RuntimeError(f"MANIFEST.sha256 hash mismatch for {rel}")

        # Verify wheels/SHA256.txt.
        wheel_sha_line = zf.read("wheels/SHA256.txt").decode("utf-8").strip()
        wm = re.fullmatch(r"([0-9a-f]{64})  " + re.escape(expected_wheel_name), wheel_sha_line)
        if not wm:
            raise RuntimeError(f"Invalid wheels/SHA256.txt: {wheel_sha_line!r}")
        if wm.group(1) != manifest[f"wheels/{expected_wheel_name}"]:
            raise RuntimeError("wheels/SHA256.txt disagrees with MANIFEST.sha256")

        # Verify exe inside ZIP.
        exe_bytes = zf.read("OrcaEditor.exe")
        exe_sha = sha256_bytes(exe_bytes)
        if expected_exe_sha256 and exe_sha != expected_exe_sha256:
            raise RuntimeError("Bundled OrcaEditor.exe SHA-256 differs from source executable")
        with tempfile.NamedTemporaryFile(suffix=".exe") as tmp_exe:
            tmp_exe.write(exe_bytes)
            tmp_exe.flush()
            inspect_pe(Path(tmp_exe.name))

        # Verify Start-Orca.ps1 uses native path only (no web launch).
        start_ps = zf.read("Start-Orca.ps1").decode("utf-8")
        for pat in FORBIDDEN_START_PATTERNS:
            if re.search(pat, start_ps, re.IGNORECASE):
                raise RuntimeError(f"Start-Orca.ps1 contains forbidden web-launch pattern {pat!r}")
        if "OrcaEditor.exe" not in start_ps or "ORCA_PYTHON" not in start_ps:
            raise RuntimeError("Start-Orca.ps1 must set ORCA_PYTHON and launch OrcaEditor.exe")

        # Verify version isolation & CRLF on scripts.
        for name in ("Install-Orca.ps1", "Start-Orca.ps1", "Uninstall-Orca.ps1"):
            raw = zf.read(name)
            if b"\n" in raw.replace(b"\r\n", b""):
                raise RuntimeError(f"{name} must use CRLF line endings for Windows")
            text = raw.decode("utf-8")
            if expected_version not in text or expected_install_dir not in text:
                raise RuntimeError(f"{name} missing version/install dir constants")
            if "1.4.0" in text:
                raise RuntimeError(f"{name} still references 1.4.0")
        install_ps = zf.read("Install-Orca.ps1").decode("utf-8")
        if expected_projects_dir not in install_ps:
            raise RuntimeError(f"Install-Orca.ps1 missing projects root {expected_projects_dir}")

        for cmd_name, target_ps in EXPECTED_CMD_TARGETS.items():
            raw = zf.read(cmd_name)
            if b"\n" in raw.replace(b"\r\n", b""):
                raise RuntimeError(f"{cmd_name} must use CRLF line endings")
            if target_ps not in raw.decode("ascii"):
                raise RuntimeError(f"{cmd_name} does not invoke {target_ps}")

        readme = zf.read("START-HERE.md").decode("utf-8")
        for token in (expected_version, expected_install_dir, expected_projects_dir):
            if token not in readme:
                raise RuntimeError(f"START-HERE.md missing {token}")
        if "1.4.0" in readme:
            raise RuntimeError("START-HERE.md still references 1.4.0")

    return {
        "zip": str(zip_path),
        "size": zip_path.stat().st_size,
        "sha256": sha256_file(zip_path),
        "entries": len(entries),
        "manifest_entries": len(manifest),
        "exe_sha256": exe_sha,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--exe", type=Path, default=DEFAULT_EXE, help="Cross-compiled Rune executable")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Output ZIP path")
    parser.add_argument("--rune-checkout", type=Path, default=None, help="Override path to pinned Rune checkout")
    parser.add_argument("--install-dir", default=None, help="Install folder name (default: PEP 440 version with + replaced by -)")
    parser.add_argument("--verify-only", action="store_true", help="Only verify an existing output ZIP")
    args = parser.parse_args()

    pyproject = load_pyproject()
    project = pyproject["project"]
    dist_name = normalize_pkg_name(project["name"]).replace("-", "_")
    version = str(project["version"])
    install_dir = args.install_dir or version.replace("+", "-")
    projects_dir = f"Projects-{install_dir}"
    wheel_name = f"{dist_name}-{version}-py3-none-any.whl"
    license_files = list(project.get("license-files", []))

    if args.verify_only:
        summary = verify_bundle_zip(
            args.out.resolve(),
            expected_version=version,
            expected_install_dir=install_dir,
            expected_projects_dir=projects_dir,
            expected_wheel_name=wheel_name,
        )
        print(json.dumps({"status": "ok", "verified": summary}, indent=2))
        return

    rune_rev = parse_rune_pin()
    rune_checkout = find_rune_checkout(rune_rev, args.rune_checkout)
    rune_notices = verify_rune_checkout(rune_checkout, rune_rev)
    pe_info = inspect_pe(args.exe.resolve())
    lock_packages = parse_lock_packages(ROOT / "requirements/windows-cp312-x64.lock")
    verify_reused_scripts()

    template_values = {
        "VERSION": version,
        "INSTALL_DIR": install_dir,
        "PROJECTS_DIR": projects_dir,
        "WHEEL_NAME": wheel_name,
        "WHEEL_NAME_REGEX": re.escape(wheel_name),
        "RUNE_REV": rune_rev[:12],
    }

    with tempfile.TemporaryDirectory(prefix="orca-rune-bundle-") as tmp_root:
        tmp = Path(tmp_root)
        wheel_dir = tmp / "wheel_build"
        wheel_dir.mkdir()
        wheel = build_wheel(wheel_dir, wheel_name)
        wheel_info = verify_wheel(wheel, version, license_files, lock_packages)

        stage = tmp / "stage"
        stage.mkdir()

        # Copy reused root files verbatim.
        for rel in REUSED_ROOT_FILES:
            src = ROOT / rel
            if not src.is_file():
                raise RuntimeError(f"Missing reused file: {src}")
            dst = stage / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)

        # Copy native GUI executable as OrcaEditor.exe.
        shutil.copyfile(args.exe.resolve(), stage / "OrcaEditor.exe")

        # Copy wheel and write wheels/SHA256.txt.
        (stage / "wheels").mkdir(parents=True, exist_ok=True)
        shutil.copyfile(wheel, stage / "wheels" / wheel_name)
        (stage / "wheels/SHA256.txt").write_text(
            f"{wheel_info['sha256']}  {wheel_name}\n", encoding="utf-8"
        )

        # Copy Rune and bundled third-party licenses.
        for rel, src in rune_notices.items():
            dst = stage / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, dst)
        shutil.copyfile(
            ROOT / "src/open_edit/integrations/diffusion/worker/vendor/LICENSE",
            stage / "docs/DIFFUSION_VENDOR_MPL-2.0.txt",
        )
        shutil.copyfile(
            ROOT / "src/open_edit/integrations/diffusion/browser/fonts/OFL.txt",
            stage / "docs/OPEN_EDIT_SANS_OFL-1.1.txt",
        )

        # Render adapted PowerShell scripts and Windows readme.
        for tpl, out_rel, crlf in (
            ("Install-Orca.ps1.in", "Install-Orca.ps1", True),
            ("Start-Orca.ps1.in", "Start-Orca.ps1", True),
            ("Uninstall-Orca.ps1.in", "Uninstall-Orca.ps1", True),
            ("START-HERE.md.in", "START-HERE.md", False),
        ):
            (stage / out_rel).write_bytes(render_template(tpl, template_values, crlf=crlf))

        # Write packaging provenance notes.
        (stage / "docs/PACKAGING-NOTES.md").write_bytes(
            write_packaging_notes(
                version=version,
                install_dir=install_dir,
                projects_dir=projects_dir,
                rune_rev=rune_rev,
                pe_info=pe_info,
                wheel_info=wheel_info,
                lock_count=len(lock_packages),
            )
        )

        # Write MANIFEST.sha256 covering every other staged file.
        manifest_lines = []
        for path in sorted(p for p in stage.rglob("*") if p.is_file()):
            rel = path.relative_to(stage).as_posix()
            manifest_lines.append(f"{sha256_file(path)}  {rel}")
        (stage / "MANIFEST.sha256").write_text(
            "\n".join(manifest_lines) + "\n", encoding="utf-8"
        )

        out_zip = args.out.resolve()
        write_zip_from_dir(stage, out_zip)
        zip_sha = sha256_file(out_zip)
        sha_sidecar = out_zip.with_name(out_zip.name + ".sha256")
        sha_sidecar.write_text(f"{zip_sha}  {out_zip.name}\n", encoding="utf-8")

    summary = verify_bundle_zip(
        out_zip,
        expected_version=version,
        expected_install_dir=install_dir,
        expected_projects_dir=projects_dir,
        expected_wheel_name=wheel_name,
        expected_exe_sha256=pe_info["sha256"],
    )
    print(
        json.dumps(
            {
                "status": "ok",
                "version": version,
                "install_dir": install_dir,
                "projects_dir": projects_dir,
                "rune_rev": rune_rev,
                "exe": pe_info,
                "wheel": wheel_info,
                "bundle": summary,
                "sha_sidecar": str(sha_sidecar),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
