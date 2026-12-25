#requires -Version 5.1
[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$InstallRoot)
Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'
$configFile = Join-Path $InstallRoot '.openedit-runtime.json'
if (-not (Test-Path -LiteralPath $configFile -PathType Leaf)) { throw 'Orca runtime configuration is missing. Run Install-Orca again.' }
$config = [IO.File]::ReadAllText($configFile) | ConvertFrom-Json
if ($config.version -ne 1) { throw 'Unsupported runtime configuration.' }
$bundle = [IO.Path]::GetFullPath((Join-Path $InstallRoot '.runtime')).TrimEnd('\') + '\'
function PrivateToolDir([string]$Value) {
    $path = [IO.Path]::GetFullPath($Value)
    if (-not $path.StartsWith($bundle,[StringComparison]::OrdinalIgnoreCase) -or -not (Test-Path -LiteralPath $path -PathType Container)) {
        throw "Missing or invalid installation-local runtime directory: $path"
    }
    return $path
}
$toolPaths = @($config.path | ForEach-Object { PrivateToolDir $_ })
if ($toolPaths.Count -ne 2) { throw 'Incomplete runtime configuration.' }
$env:Path = ($toolPaths + @($env:Path)) -join ';'
foreach ($name in 'MLT_REPOSITORY','MLT_DATA','MLT_PROFILES_PATH','QT_PLUGIN_PATH') {
    [Environment]::SetEnvironmentVariable($name,(PrivateToolDir $config.environment.$name),'Process')
}
$env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $InstallRoot 'browsers'
