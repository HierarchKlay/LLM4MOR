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
    echo 'mac.sh 适用于 macOS。Ubuntu 请使用离线包的 mipcp 命令。' >&2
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
    shift
    if ! "$py" -I -c 'import ortools, sys; sys.exit(ortools.__version__ != "9.15.6755")' 2>/dev/null; then
        "$py" -I -m pip --require-virtualenv install --only-binary=:all: ortools==9.15.6755
    fi
    export MIPCP_CHECK_NATIVE_B=1
fi

# This check uses the exact same engines and verification path as a dashboard run.
# No API or MIPLIB files are needed. Keep test data out of experiment history.
"$py" -E -s -B - "${1:-}" <<'PY'
import json
import os
import platform
import sys
import tempfile
from pathlib import Path

import highspy
import numpy
from mip_to_cp.__main__ import execute, interface

print(f"Python {platform.python_version()} ({platform.machine()}) / NumPy {numpy.__version__} / HiGHS {highspy.Highs().version()}")
print("MiniZinc", os.environ["LLM4MOR_MINIZINC"])
if not os.environ.get("MIPLIB_SOLCHECKER"):
    print("未配置官方 MIPLIB checker，本次按原始 MPS 精确回验。")

with tempfile.TemporaryDirectory(prefix="mipcp-check-") as tmp:
    out = Path(tmp) / "choice"
    args = interface().parse_args([
        "run", "example/mip_to_cp/choice.mps", "--candidate", "example/mip_to_cp/optimality_only.json",
        "--audit-limit", "8", "--seconds", "30", "--workers", "1", "--output", str(out),
    ])
    code = execute(args)
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    passed = code == 0 and report["status"] == "COMPLETED"
    for name in ("A", "B", "C"):
        group = report["groups"].get(name, {})
        result = (group.get("status"), group.get("original_objective"), group.get("verification"))
        print(name, *result)
        if result != ("OPTIMAL", "5/2", "PASS"):
            print(group.get("verification_error") or group.get("diagnostic") or report.get("diagnostic"))
            passed = False
    audit = report["groups"].get("C", {}).get("audit", {})
    if not passed or audit.get("status") != "PASS" or audit.get("pruned") != 1:
        raise SystemExit("自检失败，请参阅 docs/mac-setup.md 排查。")
    cp = report["groups"]["C"]
    print(f"{cp['minizinc_version']} / CP-SAT {cp['solver_version']}")
    if os.environ.get("MIPCP_CHECK_NATIVE_B"):
        other = Path(tmp) / "native"
        check = interface().parse_args(["run", "example/mip_to_cp/choice.mps", "--no-native",
                                        "--linear-backend", "ortools", "--seconds", "30", "--output", str(other)])
        execute(check)
        b = json.loads((other / "report.json").read_text(encoding="utf-8"))["groups"].get("B", {})
        if (b.get("status"), b.get("original_objective"), b.get("verification")) != ("OPTIMAL", "5/2", "PASS"):
            raise SystemExit("OR-Tools 原生入口自检失败。"+str(b.get("diagnostic", "")))
        print("B · OR-Tools 原生导入 MPS 自检通过，目标值 2.5。")
    print("自检通过，未调用模型 API。")

if sys.argv[1] == "demo":
    from mip_to_cp.catalog import TOY_INDEX

    out = Path("runs/Mac-demo-12")
    if out.parent.is_symlink() or out.is_symlink():
        raise SystemExit("试跑目录不能是符号链接。")
    if out.exists():
        print(f"保留已有记录 {out}，跳过重复试跑。")
    else:
        print("开始试跑 12 个合成算例，C 组使用固定模型，不调用 GPT。", flush=True)
        out.parent.mkdir(exist_ok=True)
        # Publish a single batch only after all cases finish. An interrupted
        # first launch must not prevent another attempt.
        with tempfile.TemporaryDirectory(prefix=".demo-", dir=out.parent) as tmp:
            work = Path(tmp) / "batch"
            code = execute(interface().parse_args([
                "batch", str(TOY_INDEX), str(TOY_INDEX.parent), "--scope", "collection",
                "--candidate", "example/mip_to_cp/feasible_set.json", "--audit-limit", "8",
                "--seconds", "30", "--workers", "1", "--output", str(work),
            ]))
            work.rename(out)
        if code:
            print("部分试跑未通过，请在网页查看各算例的诊断。")
    print("打开「实验记录 → Mac-demo-12 → 性能分析」查看试跑结果。")
PY

if [[ "${1:-}" == demo ]]; then shift; fi
if [[ "${1:-}" != doctor ]]; then
    exec "$py" -E -s -B -m mip_to_cp web "$@"
fi
