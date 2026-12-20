<#
.SYNOPSIS
    TeacherHelper 一键部署脚本（从 GitHub 仓库到可运行状态）。

.DESCRIPTION
    适用于 Windows 10/11 x64 的干净机器。脚本会：
      1. 找到/准备 Python 3.11（已装则用，未装则尝试 winget / uv / 官网下载）；
      2. 在项目目录创建 .venv 并安装 requirements.txt（国内可自动换镜像源重试）；
      3. 下载并校验离线语音模型 vosk-model-small-cn-0.22（可跳过）；
      4. 创建数据目录（默认 D:\TeacherAgent）；
      5. 启动应用。

    脚本可重复运行（幂等）：已存在的虚拟环境、已装好的依赖、已下载的模型都会跳过。

.PARAMETER InstallDir
    项目所在目录。默认：脚本上一级目录（即仓库根目录）。

.PARAMETER StorageDir
    数据目录。默认 D:\TeacherAgent。

.PARAMETER SkipModel
    不下载离线语音模型（语音识别不可用，其余功能正常）。

.PARAMETER Model
    语音模型：small（默认，约 44MB）或 large（约 1.3GB）。

.PARAMETER NoLaunch
    只完成部署，不启动应用（用于静默安装/自检）。

.PARAMETER Mirror
    pip 镜像源：auto（默认，官方失败后自动换清华源重试）、pypi、tsinghua、aliyun。

.PARAMETER Force
    强制重建虚拟环境并重装依赖。

.EXAMPLE
    pwsh -NoProfile -File deploy.ps1

.EXAMPLE
    pwsh -NoProfile -File deploy.ps1 -StorageDir E:\TeacherAgent -SkipModel

.NOTES
    需要 PowerShell 5.1+ / PowerShell 7。无需管理员权限。
    全部步骤均可在日志文件 deploy.log 中查看。
#>
[CmdletBinding()]
param(
    [string]$InstallDir = '',
    [string]$StorageDir = 'D:\TeacherAgent',
    [switch]$SkipModel,
    [ValidateSet('small', 'large')]
    [string]$Model = 'small',
    [switch]$NoLaunch,
    [ValidateSet('auto', 'pypi', 'tsinghua', 'aliyun')]
    [string]$Mirror = 'auto',
    [switch]$Force
)

$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'

# ---------------------------------------------------------------- 基础工具

$script:StepNo = 0
$script:LogFile = $null

function Write-Step([string]$Message) {
    $script:StepNo++
    $line = "==> [$($script:StepNo)] $Message"
    Write-Host ''
    Write-Host $line -ForegroundColor Cyan
    Add-Content -LiteralPath $script:LogFile -Value $line -Encoding UTF8
}

function Write-Info([string]$Message) {
    Write-Host "    $Message"
    Add-Content -LiteralPath $script:LogFile -Value "    $Message" -Encoding UTF8
}

function Write-Ok([string]$Message) {
    Write-Host "    [OK] $Message" -ForegroundColor Green
    Add-Content -LiteralPath $script:LogFile -Value "[OK] $Message" -Encoding UTF8
}

function Write-Warn([string]$Message) {
    Write-Host "    [WARN] $Message" -ForegroundColor Yellow
    Add-Content -LiteralPath $script:LogFile -Value "[WARN] $Message" -Encoding UTF8
}

function Fail([string]$Message) {
    Write-Host ''
    Write-Host "[ERROR] $Message" -ForegroundColor Red
    Add-Content -LiteralPath $script:LogFile -Value "[ERROR] $Message" -Encoding UTF8
    Write-Host ''
    Write-Host "部署日志：$script:LogFile" -ForegroundColor DarkGray
    exit 1
}

function Test-Python311 {
    param([string]$Exe, [string[]]$Prefix = @())
    if ([string]::IsNullOrWhiteSpace($Exe)) { return $false }
    if (-not (Test-Path -LiteralPath $Exe)) { return $false }
    try {
        $out = & $Exe @Prefix -c "import sys; print('OK' if sys.version_info[:2] == (3, 11) else 'NO')" 2>$null
        if ($LASTEXITCODE -ne 0) { return $false }
        return ((@($out) | Select-Object -Last 1 | Out-String).Trim() -eq 'OK')
    } catch { return $false }
}

function Find-Python311 {
    # 1) 项目自带 .venv
    $venvPython = Join-Path $InstallDir '.venv\Scripts\python.exe'
    if (-not $Force -and (Test-Path -LiteralPath $venvPython) -and (Test-Python311 $venvPython)) {
        return @{ Exe = $venvPython; Prefix = @(); Source = '.venv' }
    }
    # 2) PATH 上的 python
    foreach ($name in @('python', 'python3')) {
        $cmd = Get-Command $name -ErrorAction SilentlyContinue
        if ($null -ne $cmd -and (Test-Python311 $cmd.Source)) {
            return @{ Exe = $cmd.Source; Prefix = @(); Source = "PATH:$name" }
        }
    }
    # 3) py 启动器
    $py = Get-Command 'py' -ErrorAction SilentlyContinue
    if ($null -ne $py -and (Test-Python311 $py.Source @('-3.11'))) {
        return @{ Exe = $py.Source; Prefix = @('-3.11'); Source = 'py -3.11' }
    }
    # 4) 常见安装位置
    $candidates = @(
        (Join-Path $env:LOCALAPPDATA 'Programs\Python\Python311\python.exe'),
        (Join-Path $env:ProgramFiles 'Python311\python.exe'),
        (Join-Path ${env:ProgramFiles(x86)} 'Python311\python.exe')
    )
    foreach ($c in $candidates) {
        if ($c -and (Test-Python311 $c)) {
            return @{ Exe = $c; Prefix = @(); Source = $c }
        }
    }
    # 5) uv 管理的 Python
    $uvPython = Join-Path $env:APPDATA 'uv\python\cpython-3.11-windows-x86_64-none\python.exe'
    if (Test-Python311 $uvPython) {
        return @{ Exe = $uvPython; Prefix = @(); Source = 'uv python' }
    }
    return $null
}

function Install-Python311 {
    Write-Warn '未找到 Python 3.11，尝试自动安装（三种方式，任一成功即可）'

    # 方式 1：winget
    $winget = Get-Command 'winget' -ErrorAction SilentlyContinue
    if ($null -ne $winget) {
        Write-Info '方式 1/3：winget install Python.Python.3.11 ...'
        try {
            & $winget.Source install --id Python.Python.3.11 --exact --source winget `
                --accept-source-agreements --accept-package-agreements --silent 2>&1 |
                ForEach-Object { Add-Content -LiteralPath $script:LogFile -Value "      $_" -Encoding UTF8 }
        } catch {
            Write-Warn "winget 失败：$($_.Exception.Message)"
        }
        $found = Find-Python311
        if ($null -ne $found) { return $found }
    } else {
        Write-Warn '未找到 winget，跳过方式 1'
    }

    # 方式 2：uv
    $uv = Get-Command 'uv' -ErrorAction SilentlyContinue
    if ($null -ne $uv) {
        Write-Info '方式 2/3：uv python install 3.11 ...'
        try {
            & $uv.Source python install 3.11 2>&1 |
                ForEach-Object { Add-Content -LiteralPath $script:LogFile -Value "      $_" -Encoding UTF8 }
        } catch {
            Write-Warn "uv 失败：$($_.Exception.Message)"
        }
        $found = Find-Python311
        if ($null -ne $found) { return $found }
    } else {
        Write-Warn '未找到 uv，跳过方式 2'
    }

    # 方式 3：官网安装包直下
    Write-Info '方式 3/3：从 python.org 下载 Python 3.11.9 安装包（约 25MB）...'
    $installer = Join-Path $env:TEMP 'python-3.11.9-amd64.exe'
    $url = 'https://www.python.org/ftp/python/3.11.9/python-3.11.9-amd64.exe'
    try {
        if (-not (Test-Path -LiteralPath $installer)) {
            Invoke-WebRequest -Uri $url -OutFile $installer -UseBasicParsing
        }
        Write-Info '静默安装（当前用户，无需管理员）...'
        $p = Start-Process -FilePath $installer -ArgumentList @(
            '/quiet', 'InstallAllUsers=0', 'PrependPath=0', 'Include_test=0', 'Include_launcher=0'
        ) -Wait -PassThru
        Write-Info "安装程序退出码：$($p.ExitCode)"
    } catch {
        Write-Warn "官网下载/安装失败：$($_.Exception.Message)"
    }
    $found = Find-Python311
    if ($null -ne $found) { return $found }
    return $null
}

# ---------------------------------------------------------------- 主流程

try {
    # 定位项目根目录
    if ([string]::IsNullOrWhiteSpace($InstallDir)) {
        $InstallDir = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
    }
    $InstallDir = (Resolve-Path -LiteralPath $InstallDir).Path
    $script:LogFile = Join-Path $InstallDir 'deploy.log'
    if (Test-Path -LiteralPath $script:LogFile) { Remove-Item -LiteralPath $script:LogFile -Force }

    Write-Host ''
    Write-Host '==============================================' -ForegroundColor DarkCyan
    Write-Host '  TeacherHelper 一键部署' -ForegroundColor Cyan
    Write-Host '==============================================' -ForegroundColor DarkCyan
    Write-Info "项目目录：$InstallDir"
    Write-Info "数据目录：$StorageDir"
    Write-Info "日志文件：$script:LogFile"

    if (-not (Test-Path -LiteralPath (Join-Path $InstallDir 'requirements.txt'))) {
        Fail "项目目录里没有 requirements.txt：$InstallDir（请把 -InstallDir 指向仓库根目录）"
    }
    if ($PSVersionTable.PSVersion.Major -lt 5) { Fail '需要 PowerShell 5.1 或更高版本。' }

    # ---------- 1. Python ----------
    Write-Step '检查 Python 3.11'
    $python = $null
    if ($Force) {
        $venvDirForce = Join-Path $InstallDir '.venv'
        if (Test-Path -LiteralPath $venvDirForce) {
            Write-Info 'Force：删除旧虚拟环境 ...'
            Remove-Item -LiteralPath $venvDirForce -Recurse -Force
        }
    }
    $python = Find-Python311
    if ($null -eq $python) {
        $python = Install-Python311
    }
    if ($null -eq $python) {
        Fail @'
未找到可用的 Python 3.11，且自动安装失败。
请手动安装 Python 3.11 x64（https://www.python.org/downloads/release/python-3119/），
安装时勾选 "Add python.exe to PATH"，然后重新运行本脚本。
'@
    }
    Write-Ok "使用 Python 3.11：$($python.Source)"

    # ---------- 2. 虚拟环境 ----------
    Write-Step '准备虚拟环境 .venv'
    $venvDir = Join-Path $InstallDir '.venv'
    $venvPython = Join-Path $venvDir 'Scripts\python.exe'
    if (-not (Test-Path -LiteralPath $venvPython)) {
        Write-Info "创建虚拟环境：$venvDir"
        $venvArgs = @($python.Prefix) + @('-m', 'venv', $venvDir)
        & $python.Exe @venvArgs
        if ($LASTEXITCODE -ne 0) { Fail "创建虚拟环境失败（退出码 $LASTEXITCODE）。" }
        if (-not (Test-Path -LiteralPath $venvPython)) { Fail "虚拟环境创建后找不到 python.exe：$venvPython" }
    } else {
        Write-Ok '虚拟环境已存在，复用'
    }
    Write-Ok "虚拟环境 Python：$venvPython"

    # ---------- 3. 安装依赖 ----------
    Write-Step '安装依赖（requirements.txt）'
    $reqFile = Join-Path $InstallDir 'requirements.txt'
    $needInstall = $true
    if (-not $Force) {
        & $venvPython -c "import PySide6, shiboken6, vosk, sounddevice, cryptography, httpx, markdown, pygments, segno" 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) {
            $needInstall = $false
            Write-Ok '依赖已安装，跳过（如需重装请加 -Force）'
        }
    }
    if ($needInstall) {
        $mirrors = @()
        switch ($Mirror) {
            'pypi'     { $mirrors = @('https://pypi.org/simple') }
            'tsinghua' { $mirrors = @('https://pypi.tuna.tsinghua.edu.cn/simple') }
            'aliyun'   { $mirrors = @('https://mirrors.aliyun.com/pypi/simple/') }
            default    { $mirrors = @('https://pypi.org/simple', 'https://pypi.tuna.tsinghua.edu.cn/simple', 'https://mirrors.aliyun.com/pypi/simple/') }
        }
        $installed = $false
        foreach ($idx in $mirrors) {
            Write-Info "pip install -r requirements.txt  （源：$idx）"
            & $venvPython -m pip install --disable-pip-version-check --no-input `
                -i $idx --trusted-host $([Uri]$idx).Host -r $reqFile 2>&1 |
                ForEach-Object { Add-Content -LiteralPath $script:LogFile -Value "      $_" -Encoding UTF8 }
            if ($LASTEXITCODE -eq 0) { $installed = $true; break }
            Write-Warn "该源安装失败（退出码 $LASTEXITCODE），换下一个源重试 ..."
        }
        if (-not $installed) {
            Fail "依赖安装失败。可检查网络/代理，或手动运行：`n    `"$venvPython`" -m pip install -r `"$reqFile`""
        }
        Write-Ok '依赖安装完成'
    }

    # ---------- 4. 离线语音模型 ----------
    if ($SkipModel) {
        Write-Step '跳过离线语音模型（-SkipModel）'
        Write-Warn '语音识别将不可用，可在设置页改用在线 ASR 或键盘输入'
    } else {
        Write-Step "下载离线语音模型（$Model）"
        $modelScript = Join-Path $InstallDir 'scripts\download_models.ps1'
        if (-not (Test-Path -LiteralPath $modelScript)) {
            Write-Warn "找不到 $modelScript，跳过模型下载"
        } else {
            $modelDest = Join-Path $StorageDir 'models'
            & $modelScript -Destination $modelDest -Model $Model 2>&1 |
                ForEach-Object {
                    $text = [string]$_
                    Write-Host "    $text"
                    Add-Content -LiteralPath $script:LogFile -Value "    $text" -Encoding UTF8
                }
            if ($LASTEXITCODE -ne 0) {
                Write-Warn "模型下载失败（退出码 $LASTEXITCODE）；应用仍可运行，仅语音识别不可用"
            } else {
                Write-Ok "语音模型就绪：$modelDest"
            }
        }
    }

    # ---------- 5. 数据目录 ----------
    Write-Step "准备数据目录：$StorageDir"
    try {
        if (-not (Test-Path -LiteralPath $StorageDir)) {
            New-Item -ItemType Directory -Path $StorageDir -Force | Out-Null
        }
        $probe = Join-Path $StorageDir '.teacherhelper_write_test'
        Set-Content -LiteralPath $probe -Value 'ok' -Encoding ASCII
        Remove-Item -LiteralPath $probe -Force
        Write-Ok '数据目录可写'
    } catch {
        Fail "数据目录不可写：$StorageDir（$($_.Exception.Message)）"
    }
    $drive = [System.IO.Path]::GetPathRoot((Resolve-Path -LiteralPath $StorageDir).Path)
    if ($drive -and $drive.TrimEnd('\') -ieq ($env:SystemDrive)) {
        Write-Warn '数据目录在系统盘（C:）。教室还原卡会清空 C:，建议放到 D: 或 U 盘。'
    }

    # ---------- 6. 完成 ----------
    Write-Host ''
    Write-Host '==============================================' -ForegroundColor DarkCyan
    Write-Host '  部署完成' -ForegroundColor Green
    Write-Host '==============================================' -ForegroundColor DarkCyan
    Write-Host ''
    Write-Host '  启动方式：' -ForegroundColor White
    Write-Host "    `"$venvPython`" -m app --storage-dir `"$StorageDir`"" -ForegroundColor Gray
    Write-Host ''
    Write-Host '  首次使用：' -ForegroundColor White
    Write-Host '    1. 打开「设置」，选 WorkBuddy 反代（扫码登录）或填 OpenAI 兼容 API Key' -ForegroundColor Gray
    Write-Host '    2. 保存设置后回主页，选模型即可提问' -ForegroundColor Gray
    Write-Host '    3. F11 进入上课模式，Esc 退出' -ForegroundColor Gray
    Write-Host ''
    Write-Host "  日志：$script:LogFile" -ForegroundColor DarkGray
    Write-Host ''

    if (-not $NoLaunch) {
        Write-Step '启动 TeacherHelper'
        Set-Location -LiteralPath $InstallDir
        & $venvPython -m app --storage-dir $StorageDir
        exit $LASTEXITCODE
    }
    exit 0
}
catch {
    Fail "部署过程出错：$($_.Exception.Message)`n$($_.ScriptStackTrace)"
}
