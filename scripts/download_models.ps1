<#
.SYNOPSIS
    Downloads and installs the offline Vosk speech model used by TeacherHelper.

.DESCRIPTION
    Downloads the Chinese Vosk model archive, verifies its size and SHA256,
    extracts it and installs it into the model directory. The default model is
    vosk-model-small-cn-0.22 (about 44 MB). The optional large model
    vosk-model-cn-0.22 (about 1.3 GB) can be selected with -Model large.

    The model is NOT bundled with the portable application package.

.PARAMETER Destination
    Model root directory. Default: D:\TeacherAgent\models
    The final model lives in <Destination>\<model-name>.

.PARAMETER Model
    small (default) = vosk-model-small-cn-0.22
    large           = vosk-model-cn-0.22 (optional, larger and more accurate)

.PARAMETER Force
    Re-download (when a cached archive is invalid or Force is set) and reinstall
    even if the model directory already exists.

.EXAMPLE
    pwsh -NoProfile -File scripts\download_models.ps1
.EXAMPLE
    pwsh -NoProfile -File scripts\download_models.ps1 -Destination 'E:\TeacherAgent\models'
.EXAMPLE
    pwsh -NoProfile -File scripts\download_models.ps1 -Model large

.NOTES
    Uses only built-in PowerShell features (PowerShell 5.1+ / PowerShell 7).
    curl.exe is only used as a download fallback when Invoke-WebRequest fails.
#>
[CmdletBinding()]
param(
    [string]$Destination = 'D:\TeacherAgent\models',
    [ValidateSet('small', 'large')]
    [string]$Model = 'small',
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

$Models = @{
    small = @{
        Name   = 'vosk-model-small-cn-0.22'
        Url    = 'https://alphacephei.com/vosk/models/vosk-model-small-cn-0.22.zip'
        Size   = [int64]43898754
        Sha256 = '3af8b0e7e0f835ae9d414ce5df580237a3cfb08d586c9fbbb0f7ff29ad5b14ba'
    }
    large = @{
        Name   = 'vosk-model-cn-0.22'
        Url    = 'https://alphacephei.com/vosk/models/vosk-model-cn-0.22.zip'
        Size   = [int64]0            # not pinned; about 1.3 GB
        Sha256 = ''                  # not pinned; structural verification only
    }
}

function Write-Info([string]$Message) { Write-Host "[INFO] $Message" }
function Write-Ok([string]$Message) { Write-Host "[OK]   $Message" -ForegroundColor Green }
function Write-Warn([string]$Message) { Write-Host "[WARN] $Message" -ForegroundColor Yellow }

function Test-ModelDirectory {
    param([string]$Path)
    if ([string]::IsNullOrWhiteSpace($Path)) { return $false }
    if (-not (Test-Path -LiteralPath $Path -PathType Container)) { return $false }
    $amFinal = Join-Path (Join-Path $Path 'am') 'final.mdl'
    $confModel = Join-Path (Join-Path $Path 'conf') 'model.conf'
    return ((Test-Path -LiteralPath $amFinal -PathType Leaf) -or (Test-Path -LiteralPath $confModel -PathType Leaf))
}

function Get-Sha256Lower {
    param([string]$Path)
    return (Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant()
}

function Invoke-Download {
    param([string]$Url, [string]$OutFile)
    $part = $OutFile + '.part'
    if (Test-Path -LiteralPath $part) { Remove-Item -LiteralPath $part -Force }
    try {
        Write-Info "Downloading $Url"
        Invoke-WebRequest -Uri $Url -OutFile $part -UseBasicParsing | Out-Null
    } catch {
        $webErr = $_.Exception.Message
        Write-Warn "Invoke-WebRequest failed: $webErr"
        $curl = Get-Command 'curl.exe' -ErrorAction SilentlyContinue
        if ($null -eq $curl) { throw "Download failed: $webErr" }
        Write-Info 'Retrying the download with curl.exe ...'
        if (Test-Path -LiteralPath $part) { Remove-Item -LiteralPath $part -Force }
        & $curl.Source -sS -L --fail --retry 3 --retry-delay 2 -o $part $Url
        if ($LASTEXITCODE -ne 0) { throw "Download failed: curl.exe exited with code $LASTEXITCODE" }
    }
    if (-not (Test-Path -LiteralPath $part -PathType Leaf)) { throw 'Download did not produce a file.' }
    if ((Get-Item -LiteralPath $part).Length -le 0) { throw 'Downloaded file is empty.' }
    return $part
}

try {
    if ($PSVersionTable.PSVersion.Major -lt 5) { throw 'PowerShell 5.1 or later is required.' }
    try {
        [Net.ServicePointManager]::SecurityProtocol = [Net.ServicePointManager]::SecurityProtocol -bor [Net.SecurityProtocolType]::Tls12
    } catch { }

    $spec = $Models[$Model]
    $name = [string]$spec['Name']
    $url = [string]$spec['Url']
    $expectedSize = [int64]$spec['Size']
    $expectedHash = ([string]$spec['Sha256']).Trim().ToLowerInvariant()

    if ([string]::IsNullOrWhiteSpace($Destination)) { throw 'Destination must not be empty.' }
    if (-not (Test-Path -LiteralPath $Destination)) {
        New-Item -ItemType Directory -Path $Destination -Force | Out-Null
    }
    $destRoot = (Resolve-Path -LiteralPath $Destination).Path
    $targetDir = Join-Path $destRoot $name

    Write-Info "Model:       $name"
    Write-Info "Destination: $targetDir"
    if ($Model -eq 'large') {
        Write-Warn 'The large model (vosk-model-cn-0.22, about 1.3 GB) is optional. Its size and SHA256 are not pinned by this script; the extracted model is verified structurally.'
    }

    if ((Test-ModelDirectory -Path $targetDir) -and (-not $Force)) {
        Write-Ok "Model already installed: $targetDir"
        Write-Host 'Use -Force to download and install it again.'
        exit 0
    }

    $zipDir = Join-Path $destRoot 'downloads'
    if (-not (Test-Path -LiteralPath $zipDir)) {
        New-Item -ItemType Directory -Path $zipDir -Force | Out-Null
    }
    $zipPath = Join-Path $zipDir ($name + '.zip')

    $needDownload = $true
    if ((-not $Force) -and (Test-Path -LiteralPath $zipPath -PathType Leaf)) {
        $cachedSize = (Get-Item -LiteralPath $zipPath).Length
        $sizeOk = ($expectedSize -le 0) -or ($cachedSize -eq $expectedSize)
        $hashOk = $true
        if ($expectedHash -ne '') {
            $hashOk = ((Get-Sha256Lower -Path $zipPath) -eq $expectedHash)
        }
        if ($sizeOk -and $hashOk) {
            Write-Info "Using cached archive: $zipPath"
            $needDownload = $false
        } else {
            Write-Warn 'Cached archive failed validation; downloading it again.'
        }
    }

    if ($needDownload) {
        $part = Invoke-Download -Url $url -OutFile $zipPath
        $actualSize = (Get-Item -LiteralPath $part).Length
        if (($expectedSize -gt 0) -and ($actualSize -ne $expectedSize)) {
            Remove-Item -LiteralPath $part -Force -ErrorAction SilentlyContinue
            throw "Size mismatch for $url : expected $expectedSize bytes, got $actualSize bytes."
        }
        if ($expectedHash -ne '') {
            $actualHash = Get-Sha256Lower -Path $part
            if ($actualHash -ne $expectedHash) {
                Remove-Item -LiteralPath $part -Force -ErrorAction SilentlyContinue
                throw "SHA256 mismatch for $url : expected $expectedHash, got $actualHash."
            }
            Write-Ok "SHA256 verified: $actualHash"
        } else {
            Write-Warn 'No pinned SHA256 for this model; skipping hash verification.'
        }
        Move-Item -LiteralPath $part -Destination $zipPath -Force
        Write-Ok ("Archive saved: {0} ({1:N1} MB)" -f $zipPath, ($actualSize / 1MB))
    }

    $extractRoot = Join-Path $destRoot ('.extract-' + $name + '-' + [Guid]::NewGuid().ToString('N'))
    try {
        New-Item -ItemType Directory -Path $extractRoot -Force | Out-Null
        Write-Info "Extracting $zipPath ..."
        Expand-Archive -LiteralPath $zipPath -DestinationPath $extractRoot -Force

        $sourceDir = $null
        if (Test-ModelDirectory -Path $extractRoot) {
            $sourceDir = $extractRoot
        } else {
            foreach ($child in (Get-ChildItem -LiteralPath $extractRoot -Directory)) {
                if (Test-ModelDirectory -Path $child.FullName) {
                    $sourceDir = $child.FullName
                    break
                }
            }
        }
        if ($null -eq $sourceDir) {
            throw 'The archive does not contain a valid Vosk model (am\final.mdl or conf\model.conf was not found).'
        }

        if (Test-Path -LiteralPath $targetDir) {
            Remove-Item -LiteralPath $targetDir -Recurse -Force
        }
        Write-Info "Installing model into $targetDir ..."
        if ($sourceDir -eq $extractRoot) {
            New-Item -ItemType Directory -Path $targetDir -Force | Out-Null
            Get-ChildItem -LiteralPath $extractRoot -Force | Copy-Item -Destination $targetDir -Recurse -Force
        } else {
            Move-Item -LiteralPath $sourceDir -Destination $targetDir -Force
        }
    } finally {
        if (Test-Path -LiteralPath $extractRoot) {
            Remove-Item -LiteralPath $extractRoot -Recurse -Force -ErrorAction SilentlyContinue
        }
        if (Test-Path -LiteralPath ($zipPath + '.part')) {
            Remove-Item -LiteralPath ($zipPath + '.part') -Force -ErrorAction SilentlyContinue
        }
    }

    if (-not (Test-ModelDirectory -Path $targetDir)) {
        throw "Installation finished but no valid model was found at $targetDir."
    }

    $files = @(Get-ChildItem -LiteralPath $targetDir -Recurse -File)
    $total = ($files | Measure-Object -Property Length -Sum).Sum
    Write-Ok "Model ready: $targetDir"
    Write-Host ("       Files: {0}   Size: {1:N1} MB" -f $files.Count, ($total / 1MB))
    Write-Host ('       Data-directory relative path: models\' + $name)
    Write-Host '       App: Settings -> Speech recognition -> offline model directory.'
    exit 0
} catch {
    Write-Host ('[ERROR] ' + $_.Exception.Message) -ForegroundColor Red
    exit 1
}
