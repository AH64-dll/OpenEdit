"""Package a native Linux release with its matching locked Python source."""

import gzip
import tarfile

from package_rune_windows import (
    ROOT,
    find_rune_checkout,
    parse_rune_pin,
    sha256_file,
    verify_rune_checkout,
)


def main() -> None:
    revision = parse_rune_pin()
    notices = verify_rune_checkout(find_rune_checkout(revision, None), revision)
    binary = ROOT / "native/target/release/orca-editor"
    with binary.open("rb") as f:
        header = f.read(20)
    if header[:6] != b"\x7fELF\x02\x01" or header[18:20] != b"\x3e\x00":
        raise ValueError("Build the Linux x86-64 release before packaging")
    out = ROOT / "dist/Orca-Editor-Rune-Linux-x86_64.tar.gz"
    out.parent.mkdir(exist_ok=True)
    paths = [
        "README.md",
        "LICENSE",
        "Start-Orca-Rune",
        "pyproject.toml",
        "uv.lock",
        "scripts/build-linux.sh",
        "scripts/package_rune_linux.py",
        "scripts/package_rune_windows.py",
        "native/Cargo.toml",
        "native/Cargo.lock",
        "native/rust-toolchain.toml",
        "docs/RUNTIME_LICENSES.md",
        "docs/REMOTION_LICENSE.md",
    ]
    files = {key: ROOT / key for key in paths}
    files[binary.relative_to(ROOT).as_posix()] = binary
    files.update(notices)
    for folder in ("src/open_edit", "native/src", "native/assets", "tests"):
        for path in (ROOT / folder).rglob("*"):
            if {"__pycache__", "node_modules", ".pytest_cache"}.intersection(
                path.parts
            ):
                continue
            if path.is_file() and not path.is_symlink() and path.suffix != ".pyc":
                files[path.relative_to(ROOT).as_posix()] = path
    with (
        out.open("wb") as raw,
        gzip.GzipFile(fileobj=raw, mode="wb", mtime=0) as gz,
        tarfile.open(fileobj=gz, mode="w") as tar,
    ):
        for name, path in sorted(files.items()):
            info = tar.gettarinfo(str(path), arcname=f"Orca-Editor-Rune/{name}")
            info.uid = info.gid = info.mtime = 0
            info.uname = info.gname = ""
            info.mode = (
                0o755
                if path == binary
                or name in ("Start-Orca-Rune", "scripts/build-linux.sh")
                else 0o644
            )
            with path.open("rb") as f:
                tar.addfile(info, f)
    out.with_suffix(".gz.sha256").write_text(f"{sha256_file(out)}  {out.name}\n")
    print(f"{out} ({len(files)} files)")


if __name__ == "__main__":
    main()
