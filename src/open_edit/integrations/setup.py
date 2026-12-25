"""Explicit installation of independent optional editing capabilities."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path


def install(feature: str) -> None:
    if feature in ('media', 'graphics'):
        command = [sys.executable, '-I', '-m', 'open_edit.integrations.diffusion.setup']
        if feature == 'graphics':
            from open_edit.integrations.readiness import chromium_available

            command += ['--graphics']
            if os.name == 'nt':
                # npm ci below may replace a previously installed Playwright.
                # Its installer is idempotent and selects the exact revision.
                if os.environ.get('OPEN_EDIT_CHROMIUM'):
                    if not chromium_available():
                        raise ValueError('OPEN_EDIT_CHROMIUM must name an existing, absolute .exe file.')
                else:
                    command += ['--chromium']
            elif not chromium_available():
                command += ['--chromium']
        subprocess.run(command, check=True, timeout=3600)
        return
    directory = Path(__file__).parent / ('remotion' if feature == 'legacy-remotion' else 'hyperframes')
    if feature not in ('html', 'legacy-remotion'):
        raise ValueError(f'Unknown optional feature: {feature}')
    npm = shutil.which('npm')
    if not npm:
        raise RuntimeError('Install Node.js 24 and npm before setting up graphics.')
    subprocess.run([npm, 'ci', '--ignore-scripts', '--no-audit', '--no-fund'], cwd=directory,
                   check=True, timeout=300)
