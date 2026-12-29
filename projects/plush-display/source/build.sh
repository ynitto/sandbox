#!/bin/sh
# 使い方: build.sh [作業フォルダ]   必要: Python 3.13 と pip install bpy numpy scipy scikit-image pillow
set -e
cd "$(dirname "$0")"
work=${1:-$(mktemp -d)}; mkdir -p "$work"
PY=${PYTHON:-python3}
$PY mesh.py "$work"
$PY texture.py "$work" ../models 4096
$PY rig.py "$work" ../models ../models
