#!/bin/sh
set -eu
cd "$(dirname "$0")/.."
export PYTHONPATH='程式'
exec python3 -B -m unittest discover -s "測試" -v "$@"
