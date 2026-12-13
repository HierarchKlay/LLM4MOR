#!/bin/bash
# Both the CLI and dashboard use the local kit. Never install anything here.
set -euo pipefail
cd "$(dirname "$0")/.."

# Keep the installed tree in place while serving the dashboard or running a job.
if [[ -f ../.mipcp-install.lock ]] && command -v flock >/dev/null; then
    exec 9<../.mipcp-install.lock
    flock -ns 9 || { echo '正在更新离线包，请稍后重试。' >&2; exit 2; }
fi

case "${1:-}" in
    -h|--help)
        echo '用法：bash scripts/ubuntu.sh [doctor | demo | --port 8766 | web | prepare | catalog | run | batch]'
        exit 0 ;;
esac
if [[ "$(uname -s)" != Linux || "$(uname -m)" != x86_64 ]]; then
    echo 'Ubuntu 离线包需要 x86_64 Linux。' >&2
    exit 2
fi

tools="$(cd .. && pwd -P)/tools"
native=()
flags=(-E -s -B)
if [[ -d "$tools/mipcp-linux-x64" ]]; then
    kit="$tools/mipcp-linux-x64"
    py="$kit/python/bin/python3"
    native=(--native-b)
elif [[ -d "$tools/mipcp-ubuntu26-amd64" ]]; then
    kit="$tools/mipcp-ubuntu26-amd64"
    py="$kit/python/bin/python3"
elif [[ -d "$tools/mipcp-deps-py314-amd64" ]]; then
    kit="$tools/mipcp-deps-py314-amd64"
    py=$(command -v python3) || { echo '旧依赖包需要系统 Python 3.14。' >&2; exit 2; }
    "$py" -I -S -B - <<'PY'
import sysconfig
if sysconfig.get_config_var('SOABI') != 'cpython-314-x86_64-linux-gnu':
    raise SystemExit('旧依赖包需要标准 CPython 3.14，请改用完整离线包。')
PY
    unset PYTHONHOME PYTHONSAFEPATH
    export PYTHONPATH="$kit/python-deps"
    flags=(-S -B)
else
    echo '未找到 Ubuntu 离线运行环境。请将离线包安装到与仓库同级的 tools 目录。' >&2
    exit 2
fi

export LLM4MOR_MINIZINC="$kit/minizinc/bin/minizinc"
export MIPCP_MINIZINC="$LLM4MOR_MINIZINC"
export MIPLIB_SOLCHECKER="$kit/checker/solchecker"
export MZN_STDLIB_DIR="$kit/minizinc/share/minizinc"
for file in "$py" "$LLM4MOR_MINIZINC" "$kit/minizinc/bin/fzn-cp-sat" "$MIPLIB_SOLCHECKER"; do
    if [[ ! -x "$file" || ! -f "$file" ]]; then
        echo "未找到可执行文件 $file，请检查离线包和所在磁盘的执行权限。" >&2
        exit 2
    fi
done

case "${1:-}" in
    ""|doctor|demo|--port)
        exec "$py" "${flags[@]}" -m mip_to_cp.startup Ubuntu "$@" "${native[@]}" ;;
    *) exec "$py" "${flags[@]}" -m mip_to_cp "$@" ;;
esac
