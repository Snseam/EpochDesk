#!/bin/bash
# Local helper that drives the example cases on a Colab GPU through colab_bridge.py.
# Works from a git checkout or from an installed /Applications/EasyColab.app.
# Run `bash examples/colab.sh help` for the full flow.
set -eo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REMOTE_DIR="${EASYCOLAB_REMOTE_DIR:-/content/easycolab}"
COCKPIT_PORT="${EASYCOLAB_RESEARCH_PORT:-8790}"

usage() {
    cat <<'EOF'
Usage: bash examples/colab.sh <command> [args]

  wake [GPU] [bridge flags]  Allocate a bare Colab GPU (default T4), e.g. wake T4 --session-cu-cap 15
  tunnel                     Reverse tunnel so Colab jobs reach the local cockpit (keep it running)
  push                       Upload research_sdk.py and the examples to Colab
  run <case>                 Start resnet|ppo|attention|lora|all in the background on Colab
  logs [case]                Show the tail of a case log (default: list all logs)
  sync                       Pull runs Colab spooled while the tunnel was down and replay them locally
  stop                       Release every Colab instance of the active account

Env: EASYCOLAB_HOME (checkout or app Resources), EASYCOLAB_PYTHON, IDEA (hypothesis id for run)
EOF
}

find_root() {
    local cand
    for cand in "${EASYCOLAB_HOME:-}" "$HERE/.." "/Applications/EasyColab.app/Contents/Resources"; do
        if [ -n "$cand" ] && [ -f "$cand/colab_bridge.py" ]; then
            (cd "$cand" && pwd)
            return 0
        fi
    done
    echo "colab_bridge.py not found. Set EASYCOLAB_HOME to your EasyColab checkout, or install EasyColab.app into /Applications." >&2
    return 1
}

find_python() {
    local cand
    for cand in "${EASYCOLAB_PYTHON:-}" "$ROOT/.venv/bin/python" "$HOME/Library/Application Support/EasyColab/venv/bin/python"; do
        if [ -n "$cand" ] && [ -x "$cand" ]; then
            echo "$cand"
            return 0
        fi
    done
    echo python3
}

bridge() {
    "$PY" "$ROOT/colab_bridge.py" "$@"
}

remote() {
    bridge exec --command "$1" --timeout "${2:-120}" | "$PY" -c '
import json, sys
res = json.load(sys.stdin)
sys.stdout.write(res.get("stdout", ""))
sys.stderr.write(res.get("stderr", ""))
sys.exit(0 if res.get("ok") else 1)
'
}

upload() {
    local out attempt
    for attempt in 1 2 3; do
        out="$(bridge upload "$1" "$2" 2> /dev/null)"
        if grep -q '"ok": true' <<< "$out"; then
            echo "uploaded $(basename "$1") -> $2"
            return 0
        fi
        echo "upload of $(basename "$1") failed (attempt $attempt/3): $out" >&2
        sleep 3
    done
    echo "Check that a Colab instance is running: bash examples/colab.sh wake T4" >&2
    return 1
}

require_case() {
    case "${1:-}" in
        resnet | ppo | attention | lora | all) ;;
        *)
            echo "Unknown case '${1:-}'. Pick one of: resnet ppo attention lora all" >&2
            exit 2
            ;;
    esac
}

cmd_push() {
    upload "$ROOT/research_sdk.py" "$REMOTE_DIR/research_sdk.py"
    local f
    for f in "$HERE"/*.py "$HERE/run_case.sh"; do
        upload "$f" "$REMOTE_DIR/examples/$(basename "$f")"
    done
}

cmd_run() {
    require_case "$1"
    local idea_env=""
    if [ -n "${IDEA:-}" ]; then
        idea_env="IDEA=$(printf '%q' "$IDEA") "
    fi
    remote "cd $REMOTE_DIR/examples && mkdir -p logs && ${idea_env}setsid nohup bash run_case.sh $1 > logs/$1.out 2>&1 < /dev/null & echo started $1"
    echo "Follow it in the cockpit, or run: bash examples/colab.sh logs $1"
}

cmd_logs() {
    if [ -z "${1:-}" ]; then
        remote "cd $REMOTE_DIR/examples/logs 2>/dev/null && ls -lt || echo 'no logs yet: run a case first'"
        return
    fi
    require_case "$1"
    local pattern="$1*"
    if [ "$1" = "all" ]; then
        pattern="*"
    fi
    remote "cd $REMOTE_DIR/examples/logs && tail -n 15 $pattern"
}

cmd_sync() {
    local tmp
    tmp="$(mktemp -d)"
    remote "cd /root && if [ -d .easycolab_lab_spool ]; then mv .easycolab_lab_spool .easycolab_lab_spool_pull && tar czf /content/ec_spool.tgz .easycolab_lab_spool_pull && rm -rf .easycolab_lab_spool_pull && echo packed; else echo none; fi" |
        tee "$tmp/state"
    if ! grep -q packed "$tmp/state"; then
        echo "Nothing to sync: Colab has no spooled runs."
        return 0
    fi
    bridge download /content/ec_spool.tgz "$tmp/ec_spool.tgz" > /dev/null
    tar xzf "$tmp/ec_spool.tgz" -C "$tmp"
    mkdir -p "$HOME/.easycolab_lab_spool"
    cp "$tmp"/.easycolab_lab_spool_pull/*.jsonl "$HOME/.easycolab_lab_spool/"
    remote "rm -f /content/ec_spool.tgz" > /dev/null
    "$PY" "$ROOT/research_sdk.py" sync --server "http://127.0.0.1:$COCKPIT_PORT"
}

COMMAND="${1:-help}"
if [ "$COMMAND" = "help" ] || [ "$COMMAND" = "-h" ] || [ "$COMMAND" = "--help" ]; then
    usage
    exit 0
fi
shift
ROOT="$(find_root)"
PY="$(find_python)"
if ! "$PY" -c "import colab_cli" 2> /dev/null; then
    echo "Python at $PY cannot import colab_cli. Open EasyColab.app once (it installs its bridge venv)," >&2
    echo "or run: python3 -m venv .venv && .venv/bin/pip install -r requirements.txt" >&2
    exit 1
fi

case "$COMMAND" in
    wake)
        gpu="${1:-T4}"
        shift || true
        bridge wake --bare --gpu "$gpu" "$@"
        ;;
    tunnel) bridge forward --reverse "8790:$COCKPIT_PORT" ;;
    push) cmd_push ;;
    run) cmd_run "${1:-}" ;;
    logs) cmd_logs "${1:-}" ;;
    sync) cmd_sync ;;
    stop) bridge stop_all ;;
    *)
        usage >&2
        exit 2
        ;;
esac
