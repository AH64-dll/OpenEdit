#!/usr/bin/env bash
# Build the native editor in place. Optional components stay in this checkout.
set -euo pipefail
cd -- "$(dirname -- "$(readlink -f -- "$0")")/.."
export PATH="$HOME/.local/bin:$PATH"
prebuilt=no
graphics=no
menu=no
for arg in "$@"; do
    case "$arg" in
        --prebuilt) prebuilt=yes ;;
        --graphics) graphics=yes ;;
        --menu) menu=yes ;;
        *) echo "Usage: $0 [--prebuilt] [--graphics] [--menu]" >&2; exit 2 ;;
    esac
done
for tool in uv ffmpeg ffprobe melt; do
    command -v "$tool" >/dev/null || { echo "Missing required program: $tool" >&2; exit 1; }
done
uv sync --locked --python 3.12
if [[ "$prebuilt" == yes ]]; then
    test -x native/target/release/orca-editor || { echo "Missing prebuilt Orca executable." >&2; exit 1; }
else
    (cd native && cargo build --locked --release -j "${CARGO_BUILD_JOBS:-4}")
fi
if [[ "$graphics" == yes ]]; then
    for tool in node npm; do
        command -v "$tool" >/dev/null || { echo "Enable Node.js and npm on PATH for graphics." >&2; exit 1; }
    done
    mkdir -p .runtime
    export OPEN_EDIT_DIFFUSION_WORKER_DIR="$PWD/.runtime/worker"
    export OPEN_EDIT_DIFFUSION_BROWSER_DIR="$PWD/.runtime/browser"
    export PLAYWRIGHT_BROWSERS_PATH="$PWD/.runtime/browsers"
    cp -R src/open_edit/integrations/diffusion/{worker,browser} .runtime/
    .venv/bin/python -I -m open_edit.integrations.diffusion.setup --graphics
    node .runtime/browser/node_modules/playwright-core/cli.js install --only-shell chromium
    dirname "$(command -v node)" > .runtime/node-path
fi
if [[ "$menu" == yes ]]; then
    folder="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
    mkdir -p "$folder"
    file="$folder/org.orcaeditor.Rune.desktop"
    if [[ -e "$file" ]] && ! grep -qx 'X-Orca-Rune=true' "$file"; then
        echo "Existing unrelated menu entry at $file. Leaving it in place." >&2
        exit 1
    fi
    .venv/bin/python -I - "$file" <<'PY'
import pathlib, sys
root = pathlib.Path.cwd()
def escape(s):
    return s.replace('\\', '\\\\').replace('\n', '\\n').replace('\r', '\\r')
exe = str(root / 'Start-Orca-Rune').replace('%', '%%')
for char in ('\\', '"', '$', chr(96)):
    exe = exe.replace(char, '\\' + char)
pathlib.Path(sys.argv[1]).write_text(f"""[Desktop Entry]
Type=Application
Name=Orca Editor
Comment=Edit and export video with Rune
Exec="{escape(exe)}"
Icon={escape(str(root / 'native/assets/iris.svg'))}
Terminal=false
Categories=AudioVideo;Video;AudioVideoEditing;
X-Orca-Rune=true
""", encoding="utf8")
PY
    if command -v desktop-file-validate >/dev/null; then desktop-file-validate "$file"; fi
    echo "Installed menu entry in $file"
fi
echo "Launch with $PWD/Start-Orca-Rune"
