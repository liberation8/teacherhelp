<#
.SYNOPSIS
    Builds the portable Windows package for TeacherHelper.

.DESCRIPTION
    Runs PyInstaller with packaging\teacher_helper.spec (onedir, windowed,
    name TeacherHelper) and produces:
      dist\TeacherHelper\TeacherHelper.exe
      dist\TeacherHelper\TeacherHelper.exe.sha256
      dist\TeacherHelper-portable-win64.zip
      dist\TeacherHelper-portable-win64.zip.sha256

    The bundle also ships README.md, THIRD_PARTY_NOTICES.md, the full docs
    tree (including ACCEPTANCE.md, CONTRACTS.md and screenshots), the launcher
    batch file and the Chinese startup notes.

    No administrator rights are required. The offline Vosk model is NOT
    bundled; download or copy it separately (see docs\DEPLOYMENT.md).

.PARAMETER Python
    Python interpreter to run PyInstaller with. Default: <repo>\.venv\Scripts\python.exe

.PARAMETER SkipZip
    Build the onedir bundle only; do not create the portable zip.

.PARAMETER NoClean
    Keep an existing dist\TeacherHelper and build directory (incremental).

.EXAMPLE
    pwsh -NoProfile -File scripts\build_portable.ps1
#>
[CmdletBinding()]
param(
    [string]$Python = '',
    [switch]$SkipZip,
    [switch]$NoClean
)

$ErrorActionPreference = 'Stop'

$Root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
Set-Location -LiteralPath $Root

function Write-Info([string]$Message) { Write-Host "[INFO] $Message" }
function Write-Ok([string]$Message) { Write-Host "[OK]   $Message" -ForegroundColor Green }
function Fail([string]$Message) {
    Write-Host "[ERROR] $Message" -ForegroundColor Red
    exit 1
}

if ([string]::IsNullOrWhiteSpace($Python)) {
    $Python = Join-Path (Join-Path (Join-Path $Root '.venv') 'Scripts') 'python.exe'
}

$SpecFile = Join-Path (Join-Path $Root 'packaging') 'teacher_helper.spec'
$IconFile = Join-Path (Join-Path $Root 'assets') 'icon.ico'
$EntryFile = Join-Path (Join-Path $Root 'app') '__main__.py'
$DistDir = Join-Path $Root 'dist'
$BundleDir = Join-Path $DistDir 'TeacherHelper'
$ExePath = Join-Path $BundleDir 'TeacherHelper.exe'
$ZipPath = Join-Path $DistDir 'TeacherHelper-portable-win64.zip'
$WorkDir = Join-Path (Join-Path $Root 'build') 'teacher_helper'

if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    Fail ('Python interpreter not found: ' + $Python + ' . Create .venv (scripts\run_dev.ps1 does it) or pass -Python <path>.')
}
if (-not (Test-Path -LiteralPath $SpecFile -PathType Leaf)) { Fail ('Spec file not found: ' + $SpecFile) }
if (-not (Test-Path -LiteralPath $IconFile -PathType Leaf)) {
    Fail ('Icon not found: ' + $IconFile + ' . Generate it with: ' + $Python + ' scripts\make_icon.py')
}
if (-not (Test-Path -LiteralPath $EntryFile -PathType Leaf)) {
    Fail ('Application entry point not found: ' + $EntryFile + ' . The app directory must exist before packaging.')
}

& $Python -c "import PyInstaller" 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) {
    Fail ('PyInstaller is not installed for ' + $Python + ' . Run: ' + $Python + ' -m pip install -r requirements-dev.txt')
}
& $Python -m PyInstaller --version

if (-not $NoClean) {
    if (Test-Path -LiteralPath $BundleDir) { Remove-Item -LiteralPath $BundleDir -Recurse -Force }
    if (Test-Path -LiteralPath $WorkDir) { Remove-Item -LiteralPath $WorkDir -Recurse -Force }
    if (Test-Path -LiteralPath $ZipPath) { Remove-Item -LiteralPath $ZipPath -Force }
}
if (-not (Test-Path -LiteralPath $DistDir)) { New-Item -ItemType Directory -Path $DistDir -Force | Out-Null }

Write-Info 'Running PyInstaller (onedir, windowed, name TeacherHelper) ...'
& $Python -m PyInstaller --noconfirm --clean --distpath $DistDir --workpath $WorkDir $SpecFile
if ($LASTEXITCODE -ne 0) { Fail ("PyInstaller failed with exit code $LASTEXITCODE.") }
if (-not (Test-Path -LiteralPath $ExePath -PathType Leaf)) { Fail ("Build finished but " + $ExePath + " was not produced.") }
Write-Ok ("Executable built: " + $ExePath)

# ---- Extra files shipped next to the exe ----
function Copy-IntoBundle {
    param([string]$Source, [string]$DestinationDir, [string]$NewName = '', [switch]$Quiet)
    if (-not (Test-Path -LiteralPath $Source -PathType Leaf)) {
        if (-not $Quiet) { Write-Host ("[WARN] Optional file not found: " + $Source) -ForegroundColor Yellow }
        return $false
    }
    if (-not (Test-Path -LiteralPath $DestinationDir)) { New-Item -ItemType Directory -Path $DestinationDir -Force | Out-Null }
    if ([string]::IsNullOrWhiteSpace($NewName)) { $NewName = Split-Path -Leaf $Source }
    Copy-Item -LiteralPath $Source -Destination (Join-Path $DestinationDir $NewName) -Force
    return $true
}

$bundleDocs = Join-Path $BundleDir 'docs'
$bundleAssets = Join-Path $BundleDir 'assets'

$readmeText = @'
老师授课 AI 助手（TeacherHelper）绿色便携版
================================================

1. 解压整个 TeacherHelper 文件夹到任意目录（建议 D:\TeacherHelper 或 U 盘），
   不要只复制 TeacherHelper.exe：_internal 等目录必须与 exe 放在同一文件夹。
2. 双击 TeacherHelper.exe 启动，无需管理员权限。
   首次运行若出现 Windows SmartScreen 提示，点「更多信息」→「仍要运行」。
3. 数据目录默认为 D:\TeacherAgent（配置、日志、模型、导出文件都在其中）。
   若 D:\ 不可写，软件会提示选择其它可写目录；也可用命令行参数
   TeacherHelper.exe --storage-dir "E:\MyData" 指定数据目录。
4. 离线语音模型不随安装包附带，任选其一：
   a) 运行 scripts\download_models.ps1（默认下载到 D:\TeacherAgent\models），或
   b) 手动把 vosk-model-small-cn-0.22 文件夹放到 D:\TeacherAgent\models\ 下，或
   c) 在软件的「设置 → 语音识别」中选择已有的模型文件夹。
   默认相对路径：models\vosk-model-small-cn-0.22
5. 打开「设置」，填写大模型 Base URL、API Key、模型名后点「保存设置」。
   联网搜索为可选项；未配置或搜索失败时，参考资料区只显示未核实的百度百科搜索入口。
6. 详细说明见 docs\USER_GUIDE.md（使用）和 docs\DEPLOYMENT.md（部署、冰点还原、常见问题）。
7. 本程序未做代码签名；第三方组件与许可证见 THIRD_PARTY_NOTICES.md。
'@
$readmeText = $readmeText -replace "\r?\n", [Environment]::NewLine
$utf8Bom = New-Object System.Text.UTF8Encoding($true)
[System.IO.File]::WriteAllText((Join-Path $BundleDir 'README-启动说明.txt'), $readmeText, $utf8Bom)

[void](Copy-IntoBundle -Source (Join-Path $Root 'README.md') -DestinationDir $BundleDir -Quiet)
[void](Copy-IntoBundle -Source (Join-Path $Root 'THIRD_PARTY_NOTICES.md') -DestinationDir $BundleDir -Quiet)
[void](Copy-IntoBundle -Source (Join-Path $Root 'THIRD_PARTY_NOTICES.md') -DestinationDir $bundleDocs -Quiet)
foreach ($docName in @('USER_GUIDE.md', 'DEPLOYMENT.md', 'ARCHITECTURE.md', 'ACCEPTANCE.md', 'CONTRACTS.md')) {
    [void](Copy-IntoBundle -Source (Join-Path (Join-Path $Root 'docs') $docName) -DestinationDir $bundleDocs -Quiet)
}
$shotsDir = Join-Path (Join-Path $Root 'docs') 'screenshots'
if (Test-Path -LiteralPath $shotsDir -PathType Container) {
    $bundleShots = Join-Path $bundleDocs 'screenshots'
    Get-ChildItem -LiteralPath $shotsDir -Filter '*.png' -File | ForEach-Object {
        [void](Copy-IntoBundle -Source $_.FullName -DestinationDir $bundleShots -Quiet)
    }
}
[void](Copy-IntoBundle -Source $IconFile -DestinationDir $bundleAssets -Quiet)
[void](Copy-IntoBundle -Source (Join-Path (Join-Path $Root 'scripts') 'start_portable.bat') -DestinationDir $BundleDir -Quiet)

# ---- SHA-256 sidecar for the onedir exe (inside the bundle, before zipping) ----
$ExeHashPath = $ExePath + '.sha256'
$ExeHash = (Get-FileHash -LiteralPath $ExePath -Algorithm SHA256).Hash.ToLowerInvariant()
[System.IO.File]::WriteAllText($ExeHashPath, ($ExeHash + '  TeacherHelper.exe' + [Environment]::NewLine), (New-Object System.Text.UTF8Encoding($false)))
Write-Ok ("Exe SHA256: " + $ExeHash)

# ---- Zip ----
if (-not $SkipZip) {
    Write-Info ("Creating portable zip: " + $ZipPath)
    Add-Type -AssemblyName System.IO.Compression.FileSystem
    [System.IO.Compression.ZipFile]::CreateFromDirectory($BundleDir, $ZipPath, [System.IO.Compression.CompressionLevel]::Optimal, $true)
    if (-not (Test-Path -LiteralPath $ZipPath -PathType Leaf)) { Fail ("Failed to create " + $ZipPath) }
    $zipMb = (Get-Item -LiteralPath $ZipPath).Length / 1MB
    $ZipHash = (Get-FileHash -LiteralPath $ZipPath -Algorithm SHA256).Hash.ToLowerInvariant()
    [System.IO.File]::WriteAllText(($ZipPath + '.sha256'), ($ZipHash + '  ' + (Split-Path -Leaf $ZipPath) + [Environment]::NewLine), (New-Object System.Text.UTF8Encoding($false)))
    Write-Ok ("Portable zip created: {0} ({1:N1} MB)" -f $ZipPath, $zipMb)
    Write-Ok ("Zip SHA256: " + $ZipHash)
}

$totalMb = ((Get-ChildItem -LiteralPath $BundleDir -Recurse -File | Measure-Object -Property Length -Sum).Sum) / 1MB
Write-Host ''
Write-Host 'Build summary'
Write-Host ("  Bundle : {0}  ({1:N1} MB)" -f $BundleDir, $totalMb)
Write-Host ("  Exe    : " + $ExePath)
Write-Host ("  ExeHash: " + $ExeHash + "  (" + $ExeHashPath + ")")
if (-not $SkipZip) {
    Write-Host ("  Zip    : " + $ZipPath)
    Write-Host ("  ZipHash: " + $ZipHash + "  (" + $ZipPath + ".sha256)")
}
Write-Host '  Note   : The Vosk offline model is not bundled. Use scripts\download_models.ps1 or copy the model folder into the data directory.'
Write-Host '  Note   : The exe is not code-signed; Windows SmartScreen may warn on first launch.'
exit 0
