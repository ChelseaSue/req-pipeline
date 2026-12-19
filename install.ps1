# 研发自动化工作流（req-pipeline）一键安装。通常双击 install.cmd 即可，它会调用本脚本。
#   install.cmd                                  联网安装
#   install.cmd -IndexUrl https://mirror/simple  用公司 / 国内 pip 镜像
#   install.cmd -HomeDir D:\req-home             工作目录不放在默认的 %USERPROFILE%\.req-pipeline
#   install.cmd -NoShortcut -NoSkills            不建桌面图标 / 不安装 skills
#   install.cmd -NoCscope                        不自动安装 cscope（软件详细设计用，Windows 上从 MSYS2 下载）
# 可以重复运行：已有的虚拟环境、配置和工作目录都会保留。
param(
    [string]$IndexUrl = "",
    [string]$HomeDir = "",
    [switch]$NoShortcut,
    [switch]$NoSkills,
    [switch]$NoCscope
)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $Root

function Invoke-Cmd([string[]]$cmd, [string[]]$more) {
    if ($cmd.Count -gt 1) { & $cmd[0] $cmd[1..($cmd.Count - 1)] @more } else { & $cmd[0] @more }
}

function Find-Python {
    foreach ($cand in @(@("py", "-3.13"), @("py", "-3.12"), @("py", "-3.11"), @("py", "-3"), @("python"), @("python3"))) {
        if (-not (Get-Command $cand[0] -ErrorAction SilentlyContinue)) { continue }
        try {
            $v = Invoke-Cmd $cand @("-c", "import sys; print('%d.%d' % sys.version_info[:2])") 2>$null
        } catch { continue }
        if ($LASTEXITCODE -ne 0 -or -not $v) { continue }       # e.g. the Microsoft Store "python" stub
        $p = "$v".Trim().Split(".")
        if ([int]$p[0] -eq 3 -and [int]$p[1] -ge 11) { return , $cand }
    }
    return $null
}

Write-Host "== 研发自动化工作流 安装 ==" -ForegroundColor Cyan
Write-Host "程序目录：$Root"

# 1. Python
$py = Find-Python
if (-not $py) {
    Write-Host "✖ 没找到 Python 3.11 以上。请先安装 Python（建议 3.13，64 位，勾选 Add to PATH），再重新运行。" -ForegroundColor Red
    exit 1
}
Write-Host "✔ 使用 Python：$($py -join ' ')"

# 2. virtual environment (inside the program folder; never shared with other tools)
$venvPy = Join-Path $Root ".venv\Scripts\python.exe"
if (-not (Test-Path $venvPy)) {
    Write-Host "… 创建虚拟环境 .venv"
    Invoke-Cmd $py @("-m", "venv", (Join-Path $Root ".venv"))
    if ($LASTEXITCODE -ne 0 -or -not (Test-Path $venvPy)) { Write-Host "✖ 创建虚拟环境失败" -ForegroundColor Red; exit 1 }
} else {
    Write-Host "✔ 虚拟环境已存在"
}

# 3. dependencies
Write-Host "… 安装 Python 依赖（requirements.txt），网络慢时需要几分钟"
$pipArgs = @("-m", "pip", "install", "--disable-pip-version-check", "-r", (Join-Path $Root "requirements.txt"))
if ($IndexUrl) { $pipArgs += @("-i", $IndexUrl) }
$env:PYTHONUTF8 = "1"          # pip reads requirements.txt in the system code page otherwise (GBK on Chinese Windows)
& $venvPy @pipArgs
if ($LASTEXITCODE -ne 0) {
    Write-Host "✖ 依赖安装失败，原因见上方 pip 的输出。" -ForegroundColor Red
    Write-Host "  如果是网络问题（连接超时、下载很慢），可以用 -IndexUrl 指定镜像，例如：install.cmd -IndexUrl https://pypi.tuna.tsinghua.edu.cn/simple"
    exit 1
}

# 4. working directory, skills, skill entry, desktop shortcut, self-check
$setupArgs = @("-m", "orchestrator")
if ($HomeDir) { $setupArgs += @("--home", $HomeDir) }
$setupArgs += "setup"
if ($NoShortcut) { $setupArgs += "--no-shortcut" }
if ($NoSkills) { $setupArgs += "--no-skills" }
if ($NoCscope) { $setupArgs += "--no-cscope" }
& $venvPy @setupArgs
$code = $LASTEXITCODE

Write-Host ""
if ($code -eq 0) {
    Write-Host "安装完成。下一步：" -ForegroundColor Green
} else {
    Write-Host "安装已完成，但自检有必需条件不满足（见上方 ✖ 项），处理后可运行：python req.py doctor" -ForegroundColor Yellow
}
Write-Host "  1. 按 docs\安装与使用说明.md 第 4 节检查工作目录里的 projects.yaml（agent 配置、通知）"
Write-Host "  2. 双击桌面上的「软件研发工作台」，在「项目信息」页登记工程"
Write-Host "  3. 在 Claude Code 里说「提交需求 / 提交问题 …」或在软件研发工作台录入"
exit $code
