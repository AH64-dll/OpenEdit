#requires -Version 5.1
[CmdletBinding()]
param(
    [string]$ProjectsRoot,
    [string]$StarterProject,
    [switch]$Graphics,
    [switch]$Yes
)
$ErrorActionPreference = 'Stop'
# This version uses its pinned browser, never another install's inherited executable.
[Environment]::SetEnvironmentVariable('OPEN_EDIT_CHROMIUM',$null,'Process')
Set-StrictMode -Version 2.0
$Bundle = $PSScriptRoot
$Base = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'OrcaEditor'
$InstallRoot = Join-Path $Base '1.4.0-orca.3'
$OwnerStamp = 'Orca Editor / Windows x64 / 1.4.0+orca.3'
$StageFile = Join-Path $InstallRoot 'INSTALLING.txt'
$ReadyFile = Join-Path $InstallRoot 'INSTALL-COMPLETE.json'
$Phase = 'preflight'
$Handle = $null
function Checked([string]$Exe,[string[]]$ArgList) {
    & $Exe @ArgList
    if ($LASTEXITCODE -ne 0) { throw "Command failed with exit code $LASTEXITCODE during $Phase." }
}
function Assert-LocalDirectory([string]$Directory) {
    $d = [IO.DirectoryInfo]([IO.Path]::GetFullPath($Directory))
    if ($d.FullName.StartsWith('\\') -or ([IO.DriveInfo]($d.Root.FullName)).DriveFormat -ne 'NTFS') {
        throw "Use a local NTFS directory, not a network share, FAT or exFAT: $Directory"
    }
    while ($null -ne $d) {
        if ((Test-Path -LiteralPath $d.FullName) -and ((Get-Item -LiteralPath $d.FullName -Force).Attributes -band [IO.FileAttributes]::ReparsePoint)) {
            throw "Junctions or redirected directories are not supported for this candidate: $($d.FullName)"
        }
        $d = $d.Parent
    }
}
function Find-Python {
    $candidates = @()
    foreach ($name in 'py.exe','python.exe') {
        foreach ($app in @(Get-Command $name -All -CommandType Application -ErrorAction SilentlyContinue)) {
            $extra = @()
            if ($name -eq 'py.exe') { $extra = @('-3.12') }
            $candidates += @{ File=$app.Source; Extra=$extra }
        }
    }
    foreach ($item in $candidates) {
        $candidate = $item.File
        $before = @($item.Extra)
        if ($candidate -like '*\Microsoft\WindowsApps\python.exe') { continue }
        try {
            $result = @(& $candidate @before -I -c 'import sys,ctypes,sysconfig; print(sys.implementation.name,*sys.version_info[:2],ctypes.sizeof(ctypes.c_void_p),sysconfig.get_platform())' 2>$null)
            if ($LASTEXITCODE -eq 0 -and $result.Count -eq 1 -and "$($result[0])".Trim() -eq 'cpython 3 12 8 win-amd64') { return $item }
        } catch { continue }
    }
    throw 'Python is missing or the wrong architecture. Install CPython 3.12 (Windows installer, 64-bit/x64) from python.org with its py launcher, then run Install-Orca again. 32-bit/ARM64 builds, Store aliases and other Python versions do not match this lock.'
}
try {
    if ($env:OS -ne 'Windows_NT' -or -not [Environment]::Is64BitOperatingSystem) { throw 'This package requires Windows x64.' }
    if (-not $ProjectsRoot) { $ProjectsRoot = Join-Path $Base 'Projects-1.4.0-orca.3' }
    if (-not ([IO.Path]::IsPathRooted($ProjectsRoot))) { throw 'ProjectsRoot must be an absolute path.' }
    $ProjectsRoot = [IO.Path]::GetFullPath($ProjectsRoot)
    if ($ProjectsRoot.TrimEnd('\') -eq [IO.Path]::GetPathRoot($ProjectsRoot).TrimEnd('\')) { throw 'Select a dedicated folder, not a drive root.' }
    $ProjectsRoot = $ProjectsRoot.TrimEnd('\')
    if (($ProjectsRoot -eq $InstallRoot) -or $ProjectsRoot.StartsWith(($InstallRoot + '\'),[StringComparison]::OrdinalIgnoreCase) -or
        $InstallRoot.StartsWith(($ProjectsRoot + '\'),[StringComparison]::OrdinalIgnoreCase)) { throw 'Keep the project root separate from the application directory.' }
    Assert-LocalDirectory $InstallRoot
    Assert-LocalDirectory $ProjectsRoot
    if (Test-Path -LiteralPath $ReadyFile) {
        $Existing = Get-Content -LiteralPath $ReadyFile -Raw -Encoding UTF8 | ConvertFrom-Json
        if ($Existing.version -ne '1.4.0+orca.3' -or -not (Test-Path -LiteralPath (Join-Path $InstallRoot '.venv\Scripts\python.exe') -PathType Leaf) -or -not (Test-Path -LiteralPath (Join-Path $InstallRoot 'Start-Orca.ps1') -PathType Leaf)) {
            throw 'This installation is incomplete. Leave your project root alone; retire the app folder and rerun setup.'
        }
        if ($Graphics) {
            $Phase = 'adding optional browser graphics'
            if (-not $Yes -and (Read-Host 'Close the editor and its workers. Ready to download optional browser graphics and Chromium? [y/N]') -notmatch '^(?i:y|yes)$') { Write-Host 'Cancelled; no changes.'; return }
            $Handle = [IO.File]::Open((Join-Path $InstallRoot 'install.lock'),[IO.FileMode]::OpenOrCreate,[IO.FileAccess]::ReadWrite,[IO.FileShare]::None)
            & (Join-Path $InstallRoot 'Env-Tools.ps1') -InstallRoot $InstallRoot
            $env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $InstallRoot 'browsers'
            Write-Host 'Keep every editor or worker using this version closed during graphics setup.'
            Checked (Join-Path $InstallRoot '.venv\Scripts\python.exe') @('-I','-X','utf8','-m','open_edit.cli','setup','graphics')
            Write-Host 'Optional graphics setup completed. Restart the editor.'
            return
        }
        Write-Host "Orca Editor is already installed here: $InstallRoot"
        Write-Host "Start it with Start-Orca.cmd or OrcaEditor.exe in that folder. Your existing installation was not modified."
        return
    }
    foreach ($name in 'Provision-Tools.ps1','Env-Tools.ps1','Start-Orca.ps1','Start-Orca.cmd','Uninstall-Orca.ps1','Uninstall-Orca.cmd','OrcaEditor.exe','scripts\bootstrap_runtime.py','scripts\runtime-downloads.json','scripts\prepare_starter.py','requirements\windows-cp312-x64.lock','wheels\SHA256.txt') {
        if (-not (Test-Path -LiteralPath (Join-Path $Bundle $name) -PathType Leaf)) { throw "Incomplete package: missing $name. Extract the complete ZIP, not just its launcher." }
    }
    $Wheel = Join-Path $Bundle 'wheels\open_edit-1.4.0+orca.3-py3-none-any.whl'
    $HashLine = (Get-Content -LiteralPath (Join-Path $Bundle 'wheels\SHA256.txt') -Raw).Trim()
    if ($HashLine -notmatch '^([0-9a-fA-F]{64})\s+\*?open_edit-1\.4\.0\+orca\.3-py3-none-any\.whl$') { throw 'The package wheel manifest is invalid. Download the complete archive again.' }
    $Expected = $Matches[1]
    if ((Get-FileHash -LiteralPath $Wheel -Algorithm SHA256).Hash -ne $Expected) { throw 'The Orca wheel is damaged or changed; nothing was installed. Download the archive again.' }
    $Python = Find-Python
    Write-Host "Orca Editor 1.4.0+orca.3 / Windows x64"
    Write-Host "Application: $InstallRoot"
    Write-Host "Projects:    $ProjectsRoot"
    Write-Host 'This online installer downloads pinned Python wheels, media/Node tools and media worker dependencies. No admin, provider key, or account is required.'
    if ($Graphics) { Write-Host 'Optional graphics enabled: the browser worker and Chromium also download.' }
    else { Write-Host 'Optional browser graphics/Chromium are NOT installed. You can add them later with Enable-Graphics.cmd.' }
    if (-not $Yes -and (Read-Host 'Continue? [y/N]') -notmatch '^(?i:y|yes)$') { Write-Host 'Cancelled before installation.'; return }
    [IO.Directory]::CreateDirectory($Base) | Out-Null
    # Never write into an unrecognized directory. A marked in-progress install may be retried.
    if (Test-Path -LiteralPath $InstallRoot) {
        if (-not (Test-Path -LiteralPath $StageFile -PathType Leaf) -or ([IO.File]::ReadAllText($StageFile)).Trim() -ne $OwnerStamp) {
            throw "Existing directory is not a recognized unfinished Orca installation. Leave it intact; inspect or rename it yourself before retrying: $InstallRoot"
        }
    } else {
        New-Item -Path $InstallRoot -ItemType Directory -ErrorAction Stop | Out-Null
        [IO.File]::WriteAllText($StageFile,$OwnerStamp)
    }
    $Handle = [IO.File]::Open((Join-Path $InstallRoot 'install.lock'),[IO.FileMode]::OpenOrCreate,[IO.FileAccess]::ReadWrite,[IO.FileShare]::None)
    # Packaging launchers use package-local configuration; never change User/Machine PATH.
    $Phase = 'creating the Python 3.12 environment'
    $PythonParams = @($Python.Extra) + @('-I','-m','venv',(Join-Path $InstallRoot '.venv'))
    Checked $Python.File $PythonParams
    $Py = Join-Path $InstallRoot '.venv\Scripts\python.exe'
    $Phase = 'installing pinned Python wheels'
    Checked $Py @('-I','-m','pip','--isolated','--disable-pip-version-check','install','--index-url','https://pypi.org/simple','--only-binary=:all:','--require-hashes','-r',(Join-Path $Bundle 'requirements\windows-cp312-x64.lock'))
    Checked $Py @('-I','-m','pip','--isolated','--disable-pip-version-check','install','--no-index','--no-deps','--force-reinstall',$Wheel)
    Checked $Py @('-I','-m','pip','check')
    $Phase = 'provisioning media and graphics tools'
    & (Join-Path $Bundle 'Provision-Tools.ps1') -InstallRoot $InstallRoot
    & (Join-Path $Bundle 'Env-Tools.ps1') -InstallRoot $InstallRoot
    $env:OPEN_EDIT_SKILLS_DIR = Join-Path $InstallRoot '.venv\Lib\site-packages\open_edit\harness_skills'
    $env:OPEN_EDIT_PROJECTS_ROOT = $ProjectsRoot
    $env:OPEN_EDIT_REVIEW_ONLY = '1'
    $env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $InstallRoot 'browsers'
    $Feature = 'media'; if ($Graphics) { $Feature = 'graphics' }
    $Phase = "setting up the $Feature worker"
    Checked $Py @('-I','-X','utf8','-m','open_edit.cli','setup',$Feature)
    $Phase = 'preparing a separate starter project'
    $StarterArgs = @('-I','-X','utf8',(Join-Path $Bundle 'scripts\prepare_starter.py'),'--root',$ProjectsRoot,'--config-dir',(Join-Path $InstallRoot 'agent-config'))
    if ($StarterProject) { $StarterArgs += @('--project',$StarterProject) }
    Checked $Py $StarterArgs
    $Phase = 'installing launchers'
    foreach ($name in 'Start-Orca.ps1','Start-Orca.cmd','Env-Tools.ps1','Uninstall-Orca.ps1','Uninstall-Orca.cmd','OrcaEditor.exe') {
        Copy-Item -LiteralPath (Join-Path $Bundle $name) -Destination (Join-Path $InstallRoot $name) -Force
    }
    $meta = @{ name='Orca Editor'; version='1.4.0+orca.3'; projectsRoot=$ProjectsRoot; wheelSha256=$Expected }
    $TempReady = $ReadyFile + '.' + [Guid]::NewGuid().ToString('N') + '.tmp'
    [IO.File]::WriteAllText($TempReady,($meta | ConvertTo-Json))
    [IO.File]::Move($TempReady,$ReadyFile)
    Write-Host "Installed: $InstallRoot"
    Write-Host 'Next: run Start-Orca.cmd from the extracted package or OrcaEditor.exe from the installed folder.'
    Write-Host "Optional external agent configs: $(Join-Path $InstallRoot 'agent-config'). Nothing was registered automatically."
} catch {
    [Console]::Error.WriteLine("Orca setup stopped during ${Phase}: $($_.Exception.Message)")
    [Console]::Error.WriteLine('Nothing was marked ready by a failed setup. After fixing the issue, rerun Install-Orca.cmd. Do not delete your Projects folder.')
    exit 1
} finally {
    if ($null -ne $Handle) { $Handle.Dispose() }
}
