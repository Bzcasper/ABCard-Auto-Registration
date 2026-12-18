# ABCard 一键安装脚本（Windows / PowerShell）
# 用法：在解压后的目录里执行  powershell -ExecutionPolicy Bypass -File .\install.ps1
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $MyInvocation.MyCommand.Path)

function Resolve-Python {
    if (Get-Command py -ErrorAction SilentlyContinue) { return @("py", "-3") }
    if (Get-Command python -ErrorAction SilentlyContinue) { return @("python") }
    throw "未找到 Python，请先安装 Python 3.10+ 并勾选 Add to PATH"
}

$py = Resolve-Python
Write-Host "==> 创建虚拟环境 .venv"
& $py[0] $py[1..($py.Length - 1)] -m venv .venv

$venvPy = Join-Path (Get-Location) ".venv\Scripts\python.exe"
Write-Host "==> 安装依赖"
& $venvPy -m pip install --upgrade pip
& $venvPy -m pip install -r requirements.txt

Write-Host "==> 安装 Playwright Chromium（浏览器支付需要）"
& $venvPy -m playwright install chromium

if (-not (Test-Path "config.json")) {
    Copy-Item "config.example.json" "config.json"
    Write-Host "==> 已生成 config.json，请填写邮箱 / 银行卡 / 账单地址 / 住宅代理"
}
if (-not (Test-Path "proxies.txt")) {
    Copy-Item "proxies.example.txt" "proxies.txt"
    Write-Host "==> 已生成 proxies.txt，请按格式填写住宅代理（每行一个）"
}

Write-Host "==> 自检：跑单测"
& $venvPy test_all.py

Write-Host ""
Write-Host "安装完成。常用命令："
Write-Host "  单账号注册+订阅 : .\.venv\Scripts\python.exe main.py --config config.json"
Write-Host "  批量（3 个）     : .\.venv\Scripts\python.exe main.py --config config.json --count 3 --delay 30"
Write-Host "  Web UI           : .\.venv\Scripts\python.exe -m streamlit run ui.py"
Write-Host "  全链条模拟       : .\.venv\Scripts\python.exe simulate_pipeline.py --skip-go"
