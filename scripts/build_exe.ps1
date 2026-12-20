<#
.SYNOPSIS
    Builds the single-file Windows executable for TeacherHelper.

.DESCRIPTION
    Runs PyInstaller with packaging\teacher_helper_onefile.spec (onefile,
    windowed, name TeacherHelper) and stages the result as:
      dist\TeacherHelper-<version>-win64.exe
      dist\TeacherHelper-<version>-win64-说明.txt
      dist\TeacherHelper-<version>-win64.exe.sha256
      dist\THIRD_PARTY_NOTICES.md

    The single-file exe extracts its runtime to %TEMP%\_MEIxxxxx on every
    launch, so first paint is slower than the onedir build. The offline Vosk
    model is NOT bundled; put it in the data directory (default D:\TeacherAgent)
    or select it in Settings.

.PARAMETER Python
    Python interpreter used to run PyInstaller. Default: <repo>\.venv\Scripts\python.exe

.EXAMPLE
    pwsh -NoProfile -File scripts\build_exe.ps1
#>
[CmdletBinding()]
param(
    [string]$Python = ''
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

$SpecFile = Join-Path (Join-Path $Root 'packaging') 'teacher_helper_onefile.spec'
$IconFile = Join-Path (Join-Path $Root 'assets') 'icon.ico'
$EntryFile = Join-Path (Join-Path $Root 'app') '__main__.py'
$DistDir = Join-Path $Root 'dist'
$RawExe = Join-Path $DistDir 'TeacherHelper.exe'
$WorkDir = Join-Path (Join-Path $Root 'build') 'teacher_helper_onefile'

if (-not (Test-Path -LiteralPath $Python -PathType Leaf)) {
    Fail ('Python interpreter not found: ' + $Python + ' . Create .venv first or pass -Python <path>.')
}
if (-not (Test-Path -LiteralPath $SpecFile -PathType Leaf)) { Fail ('Spec file not found: ' + $SpecFile) }
if (-not (Test-Path -LiteralPath $IconFile -PathType Leaf)) {
    Fail ('Icon not found: ' + $IconFile + ' . Generate it with: ' + $Python + ' scripts\make_icon.py')
}
if (-not (Test-Path -LiteralPath $EntryFile -PathType Leaf)) {
    Fail ('Application entry point not found: ' + $EntryFile + ' .')
}

& $Python -c "import PyInstaller" 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) {
    Fail ('PyInstaller is not installed for ' + $Python + ' . Run: ' + $Python + ' -m pip install -r requirements-dev.txt')
}
& $Python -m PyInstaller --version

$Version = (& $Python -c "from app import __version__; print(__version__)").Trim()
if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($Version)) {
    Fail 'Could not read the application version from app\__init__.py.'
}
$FinalExe = Join-Path $DistDir ("TeacherHelper-{0}-win64.exe" -f $Version)
$ReadmePath = Join-Path $DistDir ("TeacherHelper-{0}-win64-说明.txt" -f $Version)
$HashPath = $FinalExe + '.sha256'

Write-Info ("Version " + $Version + "; building single-file exe (PyInstaller onefile, windowed) ...")
if (Test-Path -LiteralPath $WorkDir) { Remove-Item -LiteralPath $WorkDir -Recurse -Force }
if (Test-Path -LiteralPath $RawExe) { Remove-Item -LiteralPath $RawExe -Force }
if (-not (Test-Path -LiteralPath $DistDir)) { New-Item -ItemType Directory -Path $DistDir -Force | Out-Null }

& $Python -m PyInstaller --noconfirm --clean --distpath $DistDir --workpath $WorkDir $SpecFile
if ($LASTEXITCODE -ne 0) { Fail ("PyInstaller failed with exit code $LASTEXITCODE.") }
if (-not (Test-Path -LiteralPath $RawExe -PathType Leaf)) { Fail ("Build finished but " + $RawExe + " was not produced.") }

if (Test-Path -LiteralPath $FinalExe) { Remove-Item -LiteralPath $FinalExe -Force }
Move-Item -LiteralPath $RawExe -Destination $FinalExe
if (-not (Test-Path -LiteralPath $FinalExe -PathType Leaf)) { Fail ("Failed to stage " + $FinalExe) }

$readmeText = @'
老师授课 AI 助手（TeacherHelper）单文件 exe 版
=================================================

1. 这是一个单文件程序，直接双击本 exe 即可启动，不需要 _internal 文件夹。
   第一次启动会把运行库解压到 %TEMP% 下，通常比目录版慢几秒，请耐心等待。
   若 Windows 弹出 SmartScreen，请点「更多信息」→「仍要运行」（本程序未做代码签名）。
2. 数据目录默认 D:\TeacherAgent（配置、日志、模型、导出文件）。
   - 若 D:\ 不可写，程序会让你选择其它可写目录（如 U 盘）；
   - 也可用命令行显式指定：TeacherHelper.exe --storage-dir "E:\TeacherAgent"；
   - 或设置环境变量 TEACHER_AGENT_HOME=E:\TeacherAgent。
3. 离线语音模型不打进 exe，请任选其一：
   a) 把 vosk-model-small-cn-0.22 文件夹放到 D:\TeacherAgent\models\ 下；或
   b) 在程序「设置 → 语音识别」里选择已有模型文件夹；或
   c) 不配置模型，改用键盘输入或在设置中切换在线语音识别。
4. 打开「设置」，填写大模型 Base URL、API Key、模型名，点「保存设置」。
   联网搜索可选；未配置或搜索失败时，参考资料区只显示未核实的百度百科搜索入口。
5. 换机/还原恢复：在「设置」中导入之前导出的配置备份（可加密），输入口令即可恢复。
6. 目录版（onedir + zip）首次启动更快，适合配置固定的教室一体机；
   本单文件版适合拷贝/U 盘分发。两者功能一致、数据目录相同。
7. 第三方组件与许可证见随附的 THIRD_PARTY_NOTICES.md 及程序「关于与诊断」页。
'@
$readmeText = $readmeText -replace "\r?\n", [Environment]::NewLine
$utf8Bom = New-Object System.Text.UTF8Encoding($true)
[System.IO.File]::WriteAllText($ReadmePath, $readmeText, $utf8Bom)

$NoticesSrc = Join-Path $Root 'THIRD_PARTY_NOTICES.md'
if (Test-Path -LiteralPath $NoticesSrc -PathType Leaf) {
    Copy-Item -LiteralPath $NoticesSrc -Destination (Join-Path $DistDir 'THIRD_PARTY_NOTICES.md') -Force
}

$Hash = (Get-FileHash -LiteralPath $FinalExe -Algorithm SHA256).Hash.ToLowerInvariant()
$SizeBytes = (Get-Item -LiteralPath $FinalExe).Length
$SizeMb = $SizeBytes / 1MB
[System.IO.File]::WriteAllText($HashPath, ($Hash + '  ' + (Split-Path -Leaf $FinalExe) + [Environment]::NewLine), (New-Object System.Text.UTF8Encoding($false)))

Write-Host ''
Write-Host 'Build summary'
Write-Host ("  Exe    : " + $FinalExe)
Write-Host ("  Size   : {0:N1} MB ({1} bytes)" -f $SizeMb, $SizeBytes)
Write-Host ("  SHA256 : " + $Hash)
Write-Host ("  Notes  : " + $ReadmePath)
Write-Host ("  Hash   : " + $HashPath)
Write-Host '  Note   : Single-file exe extracts to %TEMP% on each launch; first paint is slower than the onedir build.'
Write-Host '  Note   : The Vosk offline model is not bundled. Put it in the data directory (default D:\TeacherAgent).'
Write-Host '  Note   : The exe is not code-signed; Windows SmartScreen may warn on first launch.'
exit 0
