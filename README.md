# Orca Editor for Rune

Launch **Orca Editor** from the Linux application menu or run `./Start-Orca-Rune`. To reopen a project directly, use `./Start-Orca-Rune --project "/absolute/path/to/project"`.

The desktop window, controls, timeline and video player use Rune. The editing engine runs locally through private standard input and output. Launching the desktop app opens no web server, browser tab or webview. The original Windows web installer in the source folder is preserved separately. Use the Rune packages in `dist/` for this version.

## First edit

1. Choose **+ New** and name a project folder, or use the project selector to open an existing folder containing `.open_edit/edit_graph.db`. Back up older projects before opening a copy. Keep the hidden project metadata and source files together.
2. **Import media** or drop files in an open project. Click an item in the library to append it. Click inside a timeline clip to select it and set the playhead. Press **S** to split. Changes are saved with project history.
3. Press **Space** to build a preview and play it. After a change, the first play renders the updated timeline. Use the arrow keys to step one frame. **Ctrl+Z** undoes, **Ctrl+Y** redoes, and **Delete** removes a selected clip. **Ctrl+N**, **Ctrl+O** and **Ctrl+I** create, open and import.
4. Open **Graphics** to add captions, text and shapes. **Code** opens project JSX. Apply source edits before switching projects. Text and shapes share the graphics document's time range. Captions start at the playhead.
5. **Export** creates a verified MP4 from a snapshot. Use **Show export** to locate the file. The native presets use CPU H.264. Duplicate filenames are preserved by choosing a new output name.

**Aero** is the default, based on the earlier editor's glass title bar, library, monitor and editing drawer. **Minimal** uses a compact dark layout with an inspector. The top bar changes themes without closing the project. The choice is saved for the next launch. The native version uses on-demand previews and a smaller set of graphics and export controls than the earlier editor. It does not include the full graphical keyframe editor or built-in provider chat.

## Work with an agent

Open **Guide & review** in Aero or **Agent** in Minimal. Copy the Codex TOML, OpenCode JSON or generic MCP JSON into your agent host's configuration. Restart the connection when changing projects. Each configuration is tied to one project and the local Python environment. Keep it private.

**Mark for AI** saves a timestamped instruction. In Aero, **Skills & project memory** opens persistent project guidance. Minimal has a **Guide** tab. The agent can read the brief, notes, media samples and history, then propose a labeled change. Review the operations and approve or reject them in Orca. A stale proposal needs a new review against the current revision. This connection cannot run scripts, render or apply edits on its own. Only connect hosts you trust with the project media and notes.

## Linux x86-64 setup

The prepared local checkout is ready to launch. For a fresh extraction, install `uv`, FFmpeg with libx264, FFprobe, MLT 7 with `melt`, and GStreamer with H.264/AAC playback support. Use a graphical session with a working file chooser. The prebuilt executable requires glibc 2.43 or newer. From the extracted folder, run:

```sh
./scripts/build-linux.sh --prebuilt --menu
./Start-Orca-Rune
```

To build from source on a different Linux system, install Rust via rustup and a native linker, then omit `--prebuilt`. Cargo uses the pinned toolchain and Rune commit. The bootstrap installs the locked Python 3.12 environment. Initial setup needs network access. Keep the installation folder in place or rerun setup after moving it. The optional `--menu` flag writes a per-user desktop entry.

Add `--graphics` to setup with Node.js and npm available to enable JSX edits, graphics layers and the optional headless Chromium renderer. The editor window remains native. These worker dependencies live in `.runtime/` and are not bundled in the archives.

## Windows x64

Run `Orca-Editor-Setup-<version>.exe` on 64-bit Windows 10 or 11, then open **Orca Editor** from the Start menu. Setup needs an internet connection and about 2 GB of free space. It does not need admin rights, Python or any other program. It downloads pinned, checksum-verified copies of Python, FFmpeg/MLT (from Shotcut), Node.js and the Python libraries into `%LOCALAPPDATA%\OrcaEditor`. New projects go in `Orca Projects` in your user folder.

Text and shape layers are optional and off by default. They add Chromium (about 430 MB installed), which draws them in the background. To add them later, run setup again and tick **Text and shape layers**. Captions work without them.

Remove it from **Settings > Apps > Installed apps**. Projects are kept. If setup fails, run it again to continue. Its log is `%LOCALAPPDATA%\OrcaEditor\setup-log.txt`. Setup is not code-signed, so Windows SmartScreen may warn about an unknown publisher.

**Orca-Editor-Rune-Windows-x64.zip** holds the same files with script launchers. Follow its **START-HERE.md**.

## Development checks

Run `.venv/bin/python -m pytest -q` and `(cd native && cargo test --locked)`. The tests cover real MCP review, revision conflicts, native theme switching, preview, export and selected rendering edge cases. Run `python3 scripts/package_rune_linux.py` after a release build to create the Linux archive. For Windows, build `orca-editor.exe` from `native/` with `cargo build --locked --release --target x86_64-pc-windows-gnu`, then run `python3 scripts/package_rune_windows.py` and `python3 scripts/build_windows_setup.py` from the checkout root. These need the MinGW-w64 compiler (including `windres`), `uv` and NSIS 3. For a new version, update `pyproject.toml`, `uv.lock` and `native/assets/orca.rc`.
