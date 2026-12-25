"""Create a version-local starter and optional agent snippets; never register a host."""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import stat
import sys

from open_edit.mcp.config import host_config


def ordinary(path: Path) -> None:
    """Refuse symlinks, junctions and reparse entries; do not resolve through them."""
    for part in (*reversed(path.parents), path):
        try:
            info = part.lstat()
        except FileNotFoundError:
            return
        if stat.S_ISLNK(info.st_mode) or (
            getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            raise ValueError(f"Use a regular local directory, not a link or reparse point: {part}")


def abs_path(raw: str | Path) -> Path:
    path = Path(raw).expanduser()
    if not path.is_absolute() or ".." in path.parts:
        raise ValueError(f"An absolute local path without parent traversal is required: {raw}")
    if os.name == "nt" and path.drive.startswith(chr(92) * 2):
        raise ValueError(f"Select a local drive, not a network or device path: {path}")
    ordinary(path)
    return path


def inspect_project(folder: Path) -> None:
    if os.path.lexists(folder / "edit_graph.db"):
        raise ValueError(f"Legacy or ambiguous project at {folder}; back up first. No migration was attempted.")
    data = folder / ".open_edit"
    graph = data / "edit_graph.db"
    # Existing content is never scanned/ingested and an incomplete project is never reinitialized.
    for p in (folder, data, graph, data/"assets", data/"inbox", data/"renders",
              data/"render_jobs.db", data/"render_snapshots.db", folder/"assets", folder/"notes.db"):
        ordinary(p)
    if not folder.is_dir() or not data.is_dir() or not graph.is_file():
        raise ValueError(f"Existing directory is not a complete canonical project: {folder}. No files were changed in it.")
    with graph.open("rb") as stream:
        if stream.read(16) != b"SQLite format 3\x00":
            raise ValueError(f"Project has no recognizable SQLite graph: {folder}. Recover a backup first.")


def prepare(root: Path, folder: Path, config_dir: Path) -> None:
    if folder.parent != root or folder == root:
        raise ValueError("The starter must be an immediate child of the selected projects root.")
    if config_dir.is_relative_to(root) or root.is_relative_to(config_dir):
        raise ValueError("Keep the agent-config directory separate from the projects tree.")
    if root == root.parent:
        raise ValueError("Select a dedicated project directory rather than a drive root.")
    root.mkdir(parents=True, exist_ok=True)
    os.environ["OPEN_EDIT_PROJECTS_ROOT"] = str(root)
    if not os.path.lexists(folder):
        # Reserve this exact directory without exist_ok: never initialize over user content.
        folder.mkdir()
        from open_edit.cli import cmd_init
        if cmd_init(argparse.Namespace(folder=str(folder))) != 0:
            raise ValueError(f"Could not initialize new starter: {folder}. A partial directory may remain.")
    inspect_project(folder)

    # No global host files, account credentials, direct editing, or auto-registration.
    config_dir.mkdir(parents=True, exist_ok=True)
    outputs = {}
    for name, kind in (("mcp.json", "mcp"), ("opencode.json", "opencode"), ("codex.toml", "codex")):
        path = config_dir / name
        ordinary(path)
        content = host_config(folder, kind, review_first=True, bundled_skills=True).encode("utf-8")
        outputs[path] = content
        if os.path.lexists(path):
            if not path.is_file() or path.read_bytes() != content:
                raise ValueError(f"Existing agent config was not overwritten: {path}. Move it aside to regenerate.")
    for path, content in outputs.items():
        if not os.path.lexists(path):
            with path.open("xb") as stream:
                stream.write(content)
    print(f"Starter: {folder}")
    print(f"Optional review-first agent snippets (not registered): {config_dir}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True)
    parser.add_argument("--project", help="direct child of the selected root; defaults to my-edit")
    parser.add_argument("--config-dir", required=True)
    args = parser.parse_args()
    try:
        root, config_dir = abs_path(args.root), abs_path(args.config_dir)
        raw = Path(args.project) if args.project else Path("my-edit")
        folder = abs_path(raw if raw.is_absolute() else root / raw)
        prepare(root, folder, config_dir)
    except (OSError, ValueError, RuntimeError) as exc:
        print(f"Starter setup stopped: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
