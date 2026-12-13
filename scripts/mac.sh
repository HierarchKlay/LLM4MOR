#!/bin/bash
# Compatible with the Bash 3.2 shipped by macOS. Run from a terminal.
set -euo pipefail
cd "$(dirname "$0")/.."

usage() { echo '用法：bash scripts/mac.sh [demo | doctor | native | --port 8766]'; }
case "${1:-}" in
    -h|--help) usage; exit 0 ;;
    demo|doctor|native|"") [[ $# -le 1 ]] || { usage; exit 2; } ;;
    --port) [[ $# == 2 && "$2" =~ ^[1-9][0-9]{0,4}$ && "$2" -le 65535 ]] || { usage; exit 2; } ;;
    *) usage; exit 2 ;;
esac
if [[ "$(uname -s)" != Darwin ]]; then
    echo 'mac.sh 适用于 macOS。Ubuntu 请运行 bash scripts/ubuntu.sh。' >&2
    exit 2
fi

# Some terminals do not load the Homebrew profile, especially inside an IDE.
if [[ "$(uname -m)" == arm64 ]]; then
    export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin"
else
    export PATH="$PATH:/usr/local/bin:/opt/homebrew/bin"
fi

find_minizinc() {
    local file
    for file in "${LLM4MOR_MINIZINC:-}" \
                "$HOME/Applications/MiniZincIDE.app/Contents/Resources/minizinc" \
                "/Applications/MiniZincIDE.app/Contents/Resources/minizinc" \
                "$(command -v minizinc || true)"; do
        if [[ -x "$file" && -f "$file" ]]; then
            printf '%s\n' "$file"
            return 0
        fi
    done
    return 1
}

find_python() {
    local name file
    for name in python3.14 python3.13 python3.12 python3.11 python3.10 python3.15 python3; do
        file=$(command -v "$name") || continue
        # /usr/bin/python3 may be an Xcode installer stub on a fresh Mac.
        [[ "$file" != /usr/bin/python3 ]] || continue
        if "$file" -I -c 'import sys, venv; sys.exit(not (sys.implementation.name == "cpython" and (3,10) <= sys.version_info[:2] <= (3,15)))' 2>/dev/null; then
            printf '%s\n' "$file"
            return 0
        fi
    done
    return 1
}

py=.venv-mac/bin/python
if ! minizinc=$(find_minizinc); then
    if ! command -v brew >/dev/null; then
        echo '请从 https://www.minizinc.org/downloads/ 下载 Mac 完整版并拖入「应用程序」。详见 docs/mac-setup.md。' >&2
        exit 1
    fi
    echo '首次安装 MiniZincIDE 完整版（含 OR-Tools CP-SAT）'
    brew install --cask minizincide
    minizinc=$(find_minizinc) || { echo '未找到 minizinc，请检查 MiniZincIDE.app 安装位置。' >&2; exit 1; }
fi
export LLM4MOR_MINIZINC="$minizinc"

if [[ ! -e .venv-mac ]]; then
    if ! python=$(find_python); then
        if ! command -v brew >/dev/null; then
            echo '请从 https://www.python.org/downloads/macos/ 安装 Python 3.14，重新打开终端再试。' >&2
            exit 1
        fi
        echo '首次安装 Homebrew Python 3.14'
        brew install python@3.14
        python="$(brew --prefix python@3.14)/bin/python3.14"
    fi
    "$python" -I -m venv .venv-mac
fi
if ! "$py" -I -c 'import sys; sys.exit(sys.prefix == sys.base_prefix)' 2>/dev/null; then
    echo '仓库内 .venv-mac 已失效。请将它改名备份，再运行本脚本。' >&2
    exit 1
fi
if ! "$py" -I -c 'import highspy, numpy, sys; sys.exit(highspy.Highs().version() != "1.16.1")' 2>/dev/null; then
    "$py" -I -m pip --require-virtualenv install --only-binary=:all: highspy==1.16.1 numpy
fi
if [[ "${1:-}" == native ]]; then
    if ! "$py" -I -c 'import ortools, sys; sys.exit(ortools.__version__ != "9.15.6755")' 2>/dev/null; then
        "$py" -I -m pip --require-virtualenv install --only-binary=:all: ortools==9.15.6755
    fi
fi

exec "$py" -E -s -B -m mip_to_cp.startup Mac "$@"
