#!/usr/bin/env python3
"""Provision pinned user-local media/Node runtimes; no admin rights or pip needed."""
from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import platform
import shutil
import subprocess
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path


def _bundled_command(bin_dir: Path, name: str) -> str | None:
    # An absolute, extensionless Windows path isn't expanded consistently
    # across supported Python versions. Distinguish npm.cmd from the POSIX
    # shell script also present in the Windows Node archive.
    filename = name + ('.cmd' if name == 'npm' else '.exe') if os.name == 'nt' else name
    path = bin_dir / filename
    return str(path) if path.is_file() and os.access(path, os.X_OK) else None


def _has_commands(bin_dir: Path, commands: tuple[str, ...]) -> bool:
    return all(_bundled_command(bin_dir, name) for name in commands)


def _download(url: str, target: Path, label: str) -> None:
    """Stream one file, printing progress so a slow download does not look stuck."""
    with target.open('wb') as out, urllib.request.urlopen(url, timeout=120) as response:
        total, done, shown = int(response.headers.get('Content-Length') or 0), 0, 0
        while chunk := response.read(1024 * 1024):
            out.write(chunk)
            done += len(chunk)
            percent = done * 100 // total if total else 0
            if percent >= shown + 10:
                shown = percent - percent % 10
                print(f'Runtime: {label} {shown}% of {total // 1_000_000} MB', flush=True)


def install_archive(spec: dict, folder: Path, cache: Path, commands: tuple[str, ...]) -> Path:
    destination = folder / spec['directory']
    marker = destination / '.openedit-download.sha256'
    if (marker.is_file() and marker.read_text().strip() == spec['sha256']
            and _has_commands(folder / spec['bin'], commands)):
        return folder / spec['bin']
    print(f"Runtime: preparing {spec['url'].rsplit('/', 1)[-1]}", flush=True)
    cache.mkdir(parents=True, exist_ok=True)
    archive = cache / spec['url'].rsplit('/', 1)[-1]
    def digest(path):
        with path.open('rb') as handle:
            return hashlib.file_digest(handle, 'sha256').hexdigest()
    if not archive.is_file() or digest(archive) != spec['sha256']:
        # Separate per-download staging even if two installations share a cache.
        fd, name = tempfile.mkstemp(dir=cache, prefix=archive.name + '.', suffix='.tmp')
        temporary = Path(name)
        try:
            os.close(fd)
            for attempt in range(1, 4):
                try:
                    _download(spec['url'], temporary, archive.name)
                    if digest(temporary) != spec['sha256']:
                        raise RuntimeError(f"Checksum mismatch: {archive.name}")
                    break
                except (OSError, http.client.HTTPException, RuntimeError) as exc:
                    if attempt == 3:
                        raise
                    print(f'Runtime: download interrupted ({exc}). Trying again.', flush=True)
                    time.sleep(3 * attempt)
            temporary.replace(archive)
        finally:
            temporary.unlink(missing_ok=True)
    folder.mkdir(parents=True, exist_ok=True)
    print(f'Runtime: extracting {archive.name}', flush=True)
    with tempfile.TemporaryDirectory(dir=folder) as scratch:
        if archive.suffix == '.zip':
            with zipfile.ZipFile(archive) as package:
                package.extractall(scratch)
        else:
            with tarfile.open(archive) as package:
                package.extractall(scratch, filter='data')
        extracted = Path(scratch) / spec['directory']
        if not extracted.is_dir() or not _has_commands(Path(scratch) / spec['bin'], commands):
            raise RuntimeError(f"Missing runtime executables in {archive.name}")
        (extracted / marker.name).write_text(spec['sha256'] + '\n')
        # Switch only after validating the extracted replacement. Keep the
        # previous installation recoverable if the rename fails (e.g. Windows
        # has a tool open). Both staging and backup reside on this filesystem.
        backup = None
        if destination.exists():
            backup = Path(tempfile.mkdtemp(prefix='.previous-', dir=folder)) / destination.name
            try:
                destination.rename(backup)
            except OSError:
                backup.parent.rmdir()
                raise
        try:
            extracted.rename(destination)
        except OSError:
            if backup is not None:
                backup.rename(destination)
                backup.parent.rmdir()
            raise
        if backup is not None:
            shutil.rmtree(backup.parent)
    return folder / spec['bin']


# These two MLT modules load every VST, LADSPA, LV2 and OpenFX plugin installed on
# the computer into each melt process. Orca uses none of them, and a single bad one
# (FL Studio's VST2 plugins, for example) crashes every preview and export.
# MLT splits this list on ':' on every platform.
MLT_REPOSITORY_DENY = 'libmltladspa:libmltopenfx'


def check_melt_renders(melt: str, env: dict[str, str]) -> None:
    """Render a few frames. `melt -version` also passes when plugins crash melt."""
    command = [melt, '-silent', 'color:black', 'out=5', '-consumer', 'null', 'real_time=0']
    result = subprocess.run(command, env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True,
                            errors='replace', timeout=120)
    if result.returncode:
        raise RuntimeError(f'melt cannot render (exit code {result.returncode & 0xffffffff:#x}): '
                           f'{result.stderr[-800:]}')
    print('melt: test render passed', flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--prefix', type=Path, required=True)
    parser.add_argument('--system-runtime', action='store_true', help='Use existing ffmpeg, ffprobe, melt and Node 24 instead')
    args = parser.parse_args()
    prefix = args.prefix.expanduser().resolve()
    machine = platform.machine().lower()
    if machine not in ('amd64', 'x86_64') or platform.system() not in ('Linux', 'Windows'):
        raise SystemExit('Download releases support Linux x64 and Windows x64. Other platforms can install from source.')
    target = ('windows' if os.name == 'nt' else 'linux') + '-x64'
    manifest = json.loads(Path(__file__).with_name('runtime-downloads.json').read_text())
    paths, env = [], {'MLT_REPOSITORY_DENY': MLT_REPOSITORY_DENY}
    if not args.system_runtime:
        cache = Path(os.environ.get('OPEN_EDIT_DOWNLOAD_CACHE', str(prefix / '.downloads')))
        node = install_archive(manifest['node'][target], prefix / '.runtime/node', cache, ('node', 'npm'))
        media_spec = manifest['media'][target]
        media = install_archive(media_spec, prefix / '.runtime/media', cache, ('ffmpeg', 'ffprobe', 'melt'))
        paths = [str(node), str(media)]
        if os.name == 'nt':
            env |= {'PLAYWRIGHT_BROWSERS_PATH': str(prefix / 'browsers'),
                    'MLT_REPOSITORY': str(prefix / '.runtime/media' / media_spec['repository']),
                    'MLT_DATA': str(media / 'share/mlt'),
                    'MLT_PROFILES_PATH': str(media / 'share/mlt/profiles'),
                    'QT_PLUGIN_PATH': str(prefix / '.runtime/media' / media_spec['qt_plugins'])}
    effective = dict(os.environ)
    effective['PATH'] = os.pathsep.join([*paths, effective.get('PATH', '')])
    effective.update(env)
    for name, flags in [('node', ['--version']), ('npm', ['--version']),
                        ('ffmpeg', ['-version']), ('ffprobe', ['-version']), ('melt', ['-version'])]:
        if args.system_runtime:
            binary = shutil.which(name, path=effective['PATH'])
        else:
            # A missing bundled binary must not silently verify an unrelated
            # global tool and then save the incomplete runtime as ready.
            bin_dir = node if name in ('node', 'npm') else media
            binary = _bundled_command(bin_dir, name)
        if not binary:
            raise RuntimeError(f'{name} is missing. Setup cannot claim success.')
        result = subprocess.run([binary, *flags], env=effective, capture_output=True, text=True, timeout=30)
        if result.returncode:
            raise RuntimeError(f'{name} cannot run: {result.stderr[-800:]}')
        if name == 'node' and int(result.stdout.strip().lstrip('v').split('.')[0]) < 24:
            raise RuntimeError('Node 24 or newer is required')
        print(f'{name}: {(result.stdout or result.stderr).splitlines()[0]}', flush=True)
        if name == 'melt':
            check_melt_renders(binary, effective)
    config = prefix / '.openedit-runtime.json'
    browser = os.environ.get('OPEN_EDIT_CHROMIUM')
    if not browser and config.is_file():
        # An update must retain a previously selected local browser.
        previous = json.loads(config.read_text(encoding='utf-8'))
        browser = previous.get('environment', {}).get('OPEN_EDIT_CHROMIUM')
    if browser and Path(browser).is_file():
        env['OPEN_EDIT_CHROMIUM'] = str(Path(browser).resolve())
    prefix.mkdir(parents=True, exist_ok=True)
    temp = config.with_suffix('.tmp')
    temp.write_text(json.dumps({'version': 1, 'path': paths, 'environment': env}, indent=2))
    temp.replace(config)


if __name__ == '__main__':
    main()
