#requires -Version 5.1
[CmdletBinding()]
param([ValidateRange(1024,65535)][int]$Port=8766)
$ErrorActionPreference = 'Stop'
# This version uses its pinned browser, never another install's inherited executable.
[Environment]::SetEnvironmentVariable('OPEN_EDIT_CHROMIUM',$null,'Process')
Set-StrictMode -Version 2.0
try {
    $Base = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'OrcaEditor'
    $App = Join-Path $Base '1.4.0-orca.3'
    $mark = Join-Path $App 'INSTALL-COMPLETE.json'
    if (-not (Test-Path -LiteralPath $mark -PathType Leaf)) { throw 'This version is not installed yet. Extract the complete ZIP, then run Install-Orca.cmd.' }
    $meta = Get-Content -LiteralPath $mark -Raw -Encoding UTF8 | ConvertFrom-Json
    if ($meta.version -ne '1.4.0+orca.3' -or -not ([IO.Path]::IsPathRooted([string]$meta.projectsRoot)) -or -not (Test-Path -LiteralPath $meta.projectsRoot -PathType Container)) { throw 'The project root or install settings are missing; do not create an empty replacement over existing data. Check that the project folder is available.' }
    $py = Join-Path $App '.venv\Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $py -PathType Leaf)) { throw 'The installed Python environment is missing. Keep your projects, retire this installation, then rerun Install-Orca.cmd.' }
    & (Join-Path $App 'Env-Tools.ps1') -InstallRoot $App
    $env:OPEN_EDIT_PROJECTS_ROOT = [string]$meta.projectsRoot
    $env:OPEN_EDIT_SKILLS_DIR = Join-Path $App '.venv\Lib\site-packages\open_edit\harness_skills'
    $env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $App 'browsers'
    $env:OPEN_EDIT_REVIEW_ONLY = '1'
    $env:OPEN_EDIT_SERVE_HOST = '127.0.0.1'
    $env:OPEN_EDIT_SERVE_PORT = [string]$Port
    $env:PYTHONUTF8 = '1'
    Set-Location -LiteralPath $App
    Write-Host "Projects: $($meta.projectsRoot)"
    Write-Host "When 'Uvicorn running' appears below, open http://127.0.0.1:$Port/ in your browser."
    Write-Host 'Keep this window open while editing. Press Ctrl+C here to stop the editor.'
    & $py -I -X utf8 -m open_edit.cli serve --host 127.0.0.1 --port $Port --review-only
    if ($LASTEXITCODE -ne 0) { throw "Editor closed with exit code $LASTEXITCODE. If the port is already in use, close your other Orca window or use Start-Orca.ps1 -Port 8767." }
} catch {
    [Console]::Error.WriteLine("Orca could not start: $($_.Exception.Message)")
    exit 1
}
