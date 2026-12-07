#!/bin/bash
set -euo pipefail

ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

python3 -m venv venv
source venv/bin/activate
python -m pip install --upgrade pip
pip install -r requirements-mac.txt
python -m playwright install chromium

echo
echo "Mac Python environment created successfully."
echo "Next: grant Accessibility, Screen Recording, and Automation permissions when macOS requests them."
echo "Do NOT copy Windows device credentials; create fresh Mac credentials."
