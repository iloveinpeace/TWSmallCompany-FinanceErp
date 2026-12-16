#!/bin/bash
# macOS：在 Finder 點兩下即可啟動
cd "$(dirname "$0")" || exit 1

# 重灌 macOS 後，/usr/bin/python3 只是一個「請安裝開發者工具」的空殼，要先確認真的能執行
if ! python3 -c "import sys; assert sys.version_info >= (3, 9)" >/dev/null 2>&1; then
  echo "這台 Mac 還沒有可用的 Python 3.9 以上版本。"
  echo "請在「終端機」輸入：xcode-select --install  （安裝 Apple 開發者工具，約 5～10 分鐘）"
  echo "或到 https://www.python.org/downloads/ 下載安裝 Python 3。裝好後再點兩下這個檔案。"
  read -r -p "按 Enter 關閉…"; exit 1
fi

# 虛擬環境不存在或壞掉（例如從別台電腦複製過來、重灌後 Python 路徑改變）就重建
if ! .venv/bin/python -c "import openpyxl" >/dev/null 2>&1; then
  echo "準備執行環境（第一次啟動或環境需要重建）…"
  rm -rf .venv
  python3 -m venv .venv && .venv/bin/python -m pip install -q --upgrade pip && .venv/bin/python -m pip install -q -r requirements.txt || {
    echo "安裝失敗，請確認網路連線。"; read -r -p "按 Enter 關閉…"; exit 1; }
fi
.venv/bin/python run.py "$@"
