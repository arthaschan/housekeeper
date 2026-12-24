#!/usr/bin/env bash
# 云舟 AI 工作站 · 一键启动
set -euo pipefail
cd "$(dirname "$0")"

PORT="${PORT:-8030}"

if [ ! -x .venv/bin/python ]; then
  echo "[run] 首次启动，创建虚拟环境并安装依赖…"
  python3 -m venv .venv
  .venv/bin/pip install -q --upgrade pip
  .venv/bin/pip install -q -r requirements.txt
fi

# pdftotext 是 PDF 取文的关键；缺失时只影响 PDF 导入，不影响启动
if ! command -v pdftotext >/dev/null 2>&1; then
  echo "[run] 提示：未找到 pdftotext，PDF 资料将无法导入。macOS 可执行 brew install poppler"
fi

# 多 worker：WEB_WORKERS=4 之类（生产建议 = CPU 核数）。默认 1（本地开发）。
# 定时出稿与建库种子有多进程保护，只会由一个 worker 执行。
WORKERS="${WEB_WORKERS:-1}"

echo "→ 工作台： http://127.0.0.1:${PORT}/ （workers=${WORKERS}）"
exec .venv/bin/python -m uvicorn app.main:app --host 0.0.0.0 --port "${PORT}" --workers "${WORKERS}"
