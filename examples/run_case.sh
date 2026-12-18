#!/bin/bash
# Runs one example case on the GPU machine (Colab or your own box) and streams metrics
# to the Research Cockpit at $EPOCHDESK_RESEARCH_URL (default http://127.0.0.1:8790).
# Usage: bash run_case.sh <resnet|ppo|attention|lora|all>
# Optional: IDEA=IDEA-001 links every run to a hypothesis in the cockpit.
set -eo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$HERE"
export EPOCHDESK_RESEARCH_URL="${EPOCHDESK_RESEARCH_URL:-http://127.0.0.1:8790}"
PY="${PYTHON:-python3}"
IDEA_ARGS=()
if [ -n "${IDEA:-}" ]; then
    IDEA_ARGS=(--idea "$IDEA")
fi
mkdir -p logs

run_resnet() {
    if [ ! -f data/cifar10_uint8.pt ]; then
        "$PY" resnet_cifar.py --build-cache
    fi
    for arch in plain resnet; do
        for depth in 20 56; do
            status="done"
            if [ "$arch$depth" = "plain20" ]; then
                status=baseline
            fi
            "$PY" resnet_cifar.py --arch "$arch" --depth "$depth" --status "$status" "${IDEA_ARGS[@]}" \
                > "logs/resnet_${arch}${depth}.log" 2>&1 &
        done
    done
    wait
}

run_ppo() {
    for seed in 1 2 3 4 5; do
        "$PY" ppo_cartpole.py --clip 0.2 --seed "$seed" "${IDEA_ARGS[@]}" > "logs/ppo_clip_s${seed}.log" 2>&1 &
        "$PY" ppo_cartpole.py --clip 0 --seed "$seed" "${IDEA_ARGS[@]}" > "logs/ppo_noclip_s${seed}.log" 2>&1 &
    done
    wait
}

run_attention() {
    "$PY" attn_bench.py "${IDEA_ARGS[@]}" > logs/attention.log 2>&1
}

run_lora() {
    for rank in 0 8 16; do
        "$PY" lora_gsm8k.py --rank "$rank" "${IDEA_ARGS[@]}" > "logs/lora_r${rank}.log" 2>&1
    done
}

case "${1:-}" in
    resnet) run_resnet ;;
    ppo) run_ppo ;;
    attention) run_attention ;;
    lora) run_lora ;;
    all)
        run_attention
        run_ppo
        run_resnet
        run_lora
        ;;
    *)
        echo "Usage: bash run_case.sh <resnet|ppo|attention|lora|all>" >&2
        exit 2
        ;;
esac
echo "CASE_DONE: ${1}"
