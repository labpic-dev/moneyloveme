#!/bin/zsh
set -e
ROOT="$(cd "$(dirname "$0")" && pwd)"
VENV="$ROOT/studio/.venv"
if [[ ! -x "$VENV/bin/python" ]]; then
  echo "ยังไม่ได้ติดตั้ง Money Love Me Studio กรุณาดับเบิลคลิก install.command ก่อน"
  read -r "?กด Enter เพื่อปิด..."
  exit 1
fi
export PATH="/opt/homebrew/bin:/opt/homebrew/opt/ffmpeg/bin:$PATH"
cd "$ROOT/studio"
exec "$VENV/bin/python" app.py
