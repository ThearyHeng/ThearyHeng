#!/bin/bash
# Double-click on macOS to open the app. Installs what it needs the first time.
cd "$(dirname "$0")" || exit 1

if ! python3 -c 'import sys; sys.exit(sys.version_info < (3, 9))' 2>/dev/null; then
  echo "ត្រូវការ Python 3.9 ឡើងទៅ។"
  echo "បើ Mac សួរឱ្យដំឡើង Command Line Developer Tools សូមចុច Install រួចបើក App ម្តងទៀត។"
  echo "ឬដំឡើង Python ពី https://www.python.org/downloads/"
  exit 1
fi

if ! cmp -s requirements.txt .venv/installed.txt; then
  echo "កំពុងដំឡើង (តែលើកដំបូង)..."
  python3 -m venv .venv &&
    .venv/bin/python -m pip install --quiet --disable-pip-version-check -r requirements.txt &&
    cp requirements.txt .venv/installed.txt || { echo "ដំឡើងមិនបាន។ ពិនិត្យអ៊ីនធឺណិត។"; exit 1; }
fi

exec .venv/bin/python app.py
