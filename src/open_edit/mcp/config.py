"""Small, project-bound configurations for common MCP hosts."""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from .context import resolve_project_path


def host_config(project: str | Path, format_: str = 'mcp', *, review_first: bool = False, bundled_skills: bool = False) -> str:
    root = resolve_project_path(Path(project).expanduser().resolve())
    # Resolve directories, but retain the venv interpreter symlink itself.
    command = os.path.abspath(sys.executable)
    args = ['-I', '-X', 'utf8', '-m', 'open_edit.mcp.server', '--project', str(root)]
    if review_first:
        args.append('--review-first')
    environment = {}
    if bundled_skills:
        skill_dir = Path(__file__).resolve().parents[1] / "harness_skills"
        if not (skill_dir / "open-edit-mcp.md").is_file():
            raise ValueError("The installed package is missing its bundled editing skills.")
        environment["OPEN_EDIT_SKILLS_DIR"] = str(skill_dir)
    if format_ == 'codex':
        # TOML takes Unicode scalar values; JSON's ASCII-mode surrogate pairs
        # are not valid TOML escapes for non-BMP Windows or project paths.
        toml_env = ('env = { OPEN_EDIT_SKILLS_DIR = '
                    + json.dumps(environment["OPEN_EDIT_SKILLS_DIR"], ensure_ascii=False)
                    + ' }\n') if environment else ''
        return ('[mcp_servers.openedit]\ncommand = ' + json.dumps(command, ensure_ascii=False)
                + '\nargs = ' + json.dumps(args, ensure_ascii=False) + '\n' + toml_env)
    if format_ == 'opencode':
        value = {'mcp': {'openedit': {'type': 'local', 'command': [command, *args], 'enabled': True}}}
        if environment:
            value['mcp']['openedit']['environment'] = environment
    elif format_ == 'mcp':
        value = {'mcpServers': {'openedit': {'command': command, 'args': args}}}
        if environment:
            value['mcpServers']['openedit']['env'] = environment
    else:
        raise ValueError(f'Unknown MCP configuration format: {format_}')
    return json.dumps(value, indent=2) + '\n'
