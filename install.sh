#!/usr/bin/env bash
# ABCard 一键安装脚本（Linux / macOS）
# 用法：bash install.sh
set -euo pipefail
cd "$(dirname "$0")"

PY="${PYTHON:-python3}"
if ! command -v "$PY" >/dev/null 2>&1; then
  echo "未找到 python3，请先安装 Python 3.10+"; exit 1
fi

echo "==> 创建虚拟环境 .venv"
"$PY" -m venv .venv
VENV_PY=".venv/bin/python"

echo "==> 安装依赖"
"$VENV_PY" -m pip install --upgrade pip
"$VENV_PY" -m pip install -r requirements.txt

echo "==> 安装 Playwright Chromium（浏览器支付需要）"
"$VENV_PY" -m playwright install chromium

[ -f config.json ] || { cp config.example.json config.json; echo "==> 已生成 config.json，请填写邮箱 / 银行卡 / 账单地址 / 住宅代理"; }
[ -f proxies.txt ] || { cp proxies.example.txt proxies.txt; echo "==> 已生成 proxies.txt，请填写住宅代理"; }

echo "==> 自检：跑单测"
"$VENV_PY" test_all.py

cat <<'EOF'

安装完成。常用命令：
  单账号注册+订阅 : .venv/bin/python main.py --config config.json
  批量（3 个）     : .venv/bin/python main.py --config config.json --count 3 --delay 30
  Web UI           : .venv/bin/python -m streamlit run ui.py
  全链条模拟       : .venv/bin/python simulate_pipeline.py --skip-go
EOF
