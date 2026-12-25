#requires -Version 5.1
[CmdletBinding()]
param()
$ErrorActionPreference = 'Stop'
try {
    $base = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'OrcaEditor'
    $app = Join-Path $base '1.4.0-orca.3'
    $stamp = Join-Path $app 'INSTALLING.txt'
    if (-not (Test-Path -LiteralPath $app -PathType Container)) { Write-Host 'Nothing to retire. No files changed.'; return }
    $dir = [IO.DirectoryInfo]$app
    while ($null -ne $dir) {
        if ($dir.Attributes -band [IO.FileAttributes]::ReparsePoint) { throw "Refusing to rename a redirected app path: $($dir.FullName)" }
        $dir = $dir.Parent
    }
    if (-not (Test-Path -LiteralPath $stamp -PathType Leaf) -or ([IO.File]::ReadAllText($stamp)).Trim() -ne 'Orca Editor / Windows x64 / 1.4.0+orca.3') { throw 'Directory not recognized as this Orca installation. Left untouched.' }
    $retired = '1.4.0-orca.3-retired-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
    Write-Host "This will rename $app to $retired in the same folder. It will not erase files."
    Write-Host 'Close every Orca editor, renderer and agent connection using this version before continuing.'
    if ((Read-Host 'Closed them and want to retire the app? [y/N]') -notmatch '^(?i:y|yes)$') { Write-Host 'Cancelled; no changes.'; return }
    # Do not hold the app directory as PowerShell's current directory.
    Set-Location -LiteralPath $base
    [IO.Directory]::SetCurrentDirectory($base)
    [IO.Directory]::Move($app,(Join-Path $base $retired))
    Write-Host "Retired without deleting files: $(Join-Path $base $retired)"
    Write-Host 'Your separate project root, previous versions and credentials are untouched. To reclaim space, inspect and remove only the retired app folder later.'
} catch {
    [Console]::Error.WriteLine("Orca retirement stopped: $($_.Exception.Message)")
    exit 1
}
