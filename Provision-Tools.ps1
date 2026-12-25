#requires -Version 5.1
[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$InstallRoot)
Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'
$py = Join-Path $InstallRoot '.venv\Scripts\python.exe'
if (-not (Test-Path -LiteralPath $py -PathType Leaf)) { throw 'Orca Python environment not found.' }
$helper = Join-Path $PSScriptRoot 'scripts\bootstrap_runtime.py'
# The fixed URL and expected SHA-256 for each upstream archive ship together.
# This version's download cache and browser cache are neither global nor shared.
$env:OPEN_EDIT_DOWNLOAD_CACHE = Join-Path $InstallRoot '.downloads'
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $InstallRoot 'browsers'
& $py -I -X utf8 $helper --prefix $InstallRoot
if ($LASTEXITCODE -ne 0) { throw 'Failed to download, verify, or initialize Node and the Shotcut runtime. Do not continue with a partial install.' }
