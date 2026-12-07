#!/bin/zsh
set -euo pipefail

SOURCE_DIR="$(cd "$(dirname "$0")" && pwd)"
APP_DIR="$HOME/Applications/Money Love Me Studio"
BREW=""

say() { printf "\n\033[1;35m%s\033[0m\n" "$1"; }
fail() { printf "\n\033[1;31m%s\033[0m\n" "$1"; read -r "?กด Enter เพื่อปิด..."; exit 1; }

if [[ "$(uname -s)" != "Darwin" ]]; then
  fail "ตัวติดตั้งนี้ออกแบบมาสำหรับ macOS เท่านั้น"
fi
if [[ "$(uname -m)" != "arm64" ]]; then
  fail "ตรวจพบว่าไม่ใช่ Apple Silicon (arm64) — แพ็กเกจนี้เตรียมไว้สำหรับ Mac M1/M2/M3/M4"
fi

say "Money Love Me Studio · ติดตั้งสำหรับ Apple Silicon"
mkdir -p "$HOME/Applications" "$APP_DIR"

# Copy application files without touching existing project data.
/usr/bin/ditto "$SOURCE_DIR/studio" "$APP_DIR/studio"
mkdir -p "$APP_DIR/resources"
cp "$SOURCE_DIR/resources/cartoon-story-pack.zip" "$APP_DIR/resources/cartoon-story-pack.zip"
cp "$SOURCE_DIR/resources/voice_reference_15s.wav" "$APP_DIR/resources/voice_reference_15s.wav"
/usr/bin/ditto "$SOURCE_DIR/samples" "$APP_DIR/samples"
cp "$SOURCE_DIR/requirements.txt" "$APP_DIR/requirements.txt"
cp "$SOURCE_DIR/start.command" "$APP_DIR/start.command"
cp "$SOURCE_DIR/README_TH.md" "$APP_DIR/README_TH.md"
chmod +x "$APP_DIR/start.command"

if ! /usr/bin/xcode-select -p >/dev/null 2>&1; then
  say "กำลังเปิดตัวติดตั้ง Apple Command Line Tools (จำเป็นสำหรับ Homebrew บางเครื่อง)"
  /usr/bin/xcode-select --install >/dev/null 2>&1 || true
  echo "กรุณากด Install ในหน้าต่างที่ macOS แสดงขึ้นมา เมื่อติดตั้งเสร็จให้กลับมาที่หน้าต่างนี้"
  while ! /usr/bin/xcode-select -p >/dev/null 2>&1; do sleep 8; done
fi

if command -v brew >/dev/null 2>&1; then
  BREW="$(command -v brew)"
elif [[ -x /opt/homebrew/bin/brew ]]; then
  BREW="/opt/homebrew/bin/brew"
elif [[ -x /usr/local/bin/brew ]]; then
  BREW="/usr/local/bin/brew"
else
  say "ไม่พบ Homebrew · กำลังติดตั้ง Homebrew จากเว็บไซต์ทางการ"
  /bin/bash -c "$(/usr/bin/curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)"
  if [[ -x /opt/homebrew/bin/brew ]]; then BREW="/opt/homebrew/bin/brew"; fi
fi
[[ -n "$BREW" && -x "$BREW" ]] || fail "ติดตั้ง Homebrew ไม่สำเร็จ ตรวจข้อความใน Terminal แล้วลองใหม่"
eval "$("$BREW" shellenv)"

say "ตรวจและติดตั้ง Python 3.12 กับ FFmpeg"
"$BREW" list python@3.12 >/dev/null 2>&1 || "$BREW" install python@3.12
"$BREW" list ffmpeg >/dev/null 2>&1 || "$BREW" install ffmpeg
PYTHON="$($BREW --prefix python@3.12)/bin/python3.12"
[[ -x "$PYTHON" ]] || PYTHON="$(command -v python3)"

say "สร้างสภาพแวดล้อมแยกสำหรับ Money Love Me Studio"
VENV="$APP_DIR/studio/.venv"
"$PYTHON" -m venv "$VENV"
"$VENV/bin/python" -m pip install --upgrade pip wheel
"$VENV/bin/python" -m pip install -r "$APP_DIR/requirements.txt"

say "ติดตั้ง Chromium สำหรับ Cartoon Story Pack"
"$VENV/bin/python" -m playwright install chromium

say "แตกไฟล์ Cartoon Story Pack ตัวจริง"
mkdir -p "$APP_DIR/resources/cartoon-story-pack"
/usr/bin/unzip -q -o "$APP_DIR/resources/cartoon-story-pack.zip" -d "$APP_DIR/resources"
# The source archive contains the root folder cartoon-story-pack/.
[[ -f "$APP_DIR/resources/cartoon-story-pack/SKILL.md" ]] || fail "แตก Cartoon Story Pack ไม่สำเร็จ"

say "ตรวจระบบและทดสอบ Engine"
export PATH="/opt/homebrew/bin:/opt/homebrew/opt/ffmpeg/bin:$PATH"
cd "$APP_DIR/resources/cartoon-story-pack"
"$VENV/bin/python" scripts/check.py || fail "ทดสอบ Cartoon Story Pack ไม่ผ่าน ตรวจ log ด้านบนก่อนใช้งาน"

say "ติดตั้งเสร็จแล้ว · กำลังเปิด Money Love Me Studio"
chmod +x "$APP_DIR/start.command"
cd "$APP_DIR"
exec ./start.command
