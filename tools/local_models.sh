#!/usr/bin/env bash
set -euo pipefail
mkdir -p .models
pidfile=.models/gateway.pid
if [ -f "$pidfile" ] && grep -aq 'nimbus.local_models:app' "/proc/$(cat "$pidfile")/cmdline" 2>/dev/null; then
    if [[ ${1:-up} == down ]]; then
        kill "$(cat "$pidfile")"
        rm -f "$pidfile"
    fi
    exit 0
fi
[[ ${1:-up} == down ]] && exit 0
ollama show qwen3:8b >/dev/null || ollama pull qwen3:8b
export MODEL_GATEWAY_KEY=$(sed -n 's/^MODEL_GATEWAY_KEY=//p' .env)
export TOKENIZERS_PARALLELISM=false
host=$(docker network inspect bridge --format '{{(index .IPAM.Config 0).Gateway}}')
if [ -f "$HOME/.cache/huggingface/hub/models--intfloat--multilingual-e5-small/snapshots/614241f622f53c4eeff9890bdc4f31cfecc418b3/model.safetensors" ]; then
    export HF_HUB_OFFLINE=1
fi
if [ ! -x .models/venv/bin/python ]; then uv venv --python 3.12 .models/venv; fi
deps=(--python .models/venv/bin/python --index https://download.pytorch.org/whl/cpu -r tools/local-models.txt)
uv pip install --offline "${deps[@]}" 2>/dev/null || uv pip install "${deps[@]}"
nohup setsid .models/venv/bin/python -m uvicorn nimbus.local_models:app --host "$host" --port 11435 >.models/gateway.log 2>&1 </dev/null &
echo $! > "$pidfile"
for i in {1..120}; do
    curl -fsS --noproxy '*' "http://$host:11435/openapi.json" >/dev/null 2>&1 && exit 0
    sleep 1
done
tail .models/gateway.log
exit 1
