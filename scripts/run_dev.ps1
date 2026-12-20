<#
.SYNOPSIS
    Runs TeacherHelper from source with the project virtual environment.

.DESCRIPTION
    Creates .venv with Python 3.11 when it is missing, installs
    requirements-dev.txt when requested (-Install) or when required runtime
    packages are missing, then starts the application via "python -m app".

.PARAMETER Install
    Force "pip install -r requirements-dev.txt" before starting.

.PARAMETER AppArgs
    Optional arguments forwarded to the application, e.g. --storage-dir D:\TeacherAgent

.EXAMPLE
    pwsh -NoProfile -File scripts\run_dev.ps1
.EXAMPLE
    pwsh -NoProfile -File scripts\run_dev.ps1 -Install
.EXAMPLE
    pwsh -NoProfile -File scripts\run_dev.ps1 --storage-dir D:\TeacherAgent
#>
[CmdletBinding()]
param(
    [switch]$Install,
    [Parameter(ValueFromRemainingArguments = $true)]
    [string[]]$AppArgs
)

$ErrorActionPreference = 'Stop'

$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Set-Location -LiteralPath $Root

$VenvDir = Join-Path $Root '.venv'
$VenvScripts = Join-Path $VenvDir 'Scripts'
$VenvPython = Join-Path $VenvScripts 'python.exe'
$Requirements = Join-Path $Root 'requirements-dev.txt'

function Test-Python311 {
    param([string]$Command, [string[]]$Prefix)
    try {
        $out = & $Command @Prefix -c "import sys; print(1 if sys.version_info[:2] == (3, 11) else 0)" 2>$null
        if ($LASTEXITCODE -ne 0) { return $false }
        $last = @($out) | Select-Object -Last 1
        return (([string]$last).Trim() -eq '1')
    } catch {
        return $false
    }
}

function Find-BasePython {
    $py = Get-Command 'py' -ErrorAction SilentlyContinue
    if ($null -ne $py) {
        if (Test-Python311 -Command $py.Source -Prefix @('-3.11')) {
            return @{ Command = $py.Source; Prefix = @('-3.11') }
        }
    }
    foreach ($name in @('python', 'python3')) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if (($null -ne $cmd) -and (Test-Python311 -Command $cmd.Source -Prefix @())) {
            return @{ Command = $cmd.Source; Prefix = @() }
        }
    }
    return $null
}

function Test-RuntimeImports {
    & $VenvPython -c "import PySide6, shiboken6, vosk, sounddevice, cryptography, httpx, markdown, pygments" 2>$null | Out-Null
    return ($LASTEXITCODE -eq 0)
}

if (-not (Test-Path -LiteralPath $VenvPython -PathType Leaf)) {
    $base = Find-BasePython
    if ($null -eq $base) {
        Write-Host '[ERROR] Python 3.11 was not found. Install Python 3.11 x64 from python.org (or the py launcher with 3.11), then re-run this script.' -ForegroundColor Red
        exit 1
    }
    Write-Host "[INFO] Creating virtual environment: $VenvDir"
    $venvArgs = @($base.Prefix) + @('-m', 'venv', $VenvDir)
    & $base.Command @venvArgs
    if ($LASTEXITCODE -ne 0) {
        Write-Host '[ERROR] Failed to create the virtual environment.' -ForegroundColor Red
        exit 1
    }
    $Install = $true
}

if (-not (Test-Path -LiteralPath $Requirements -PathType Leaf)) {
    Write-Host "[ERROR] Missing requirements file: $Requirements" -ForegroundColor Red
    exit 1
}

if ($Install -or (-not (Test-RuntimeImports))) {
    Write-Host "[INFO] Installing dependencies from $Requirements ..."
    & $VenvPython -m pip install -r $Requirements
    if ($LASTEXITCODE -ne 0) {
        Write-Host '[ERROR] pip install failed. Check the network/proxy and try again.' -ForegroundColor Red
        exit 1
    }
}

Write-Host "[INFO] Starting TeacherHelper from source (project root: $Root)"
if ($AppArgs -and $AppArgs.Count -gt 0) {
    & $VenvPython -m app @AppArgs
} else {
    & $VenvPython -m app
}
exit $LASTEXITCODE
