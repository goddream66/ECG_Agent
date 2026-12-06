#!/usr/bin/env bash
# Launch in the pinned ECG_Agent experiment checkout on Hong.
set -euo pipefail

code_link="${ECG_AGENT_EXPERIMENT_CODE:-$HOME/ECG_Agent_experiments_current}"
python="${ECG_AGENT_EXPERIMENT_PYTHON:-$HOME/.venvs/ecg-agent-py310/bin/python}"
torch_site="${ECG_AGENT_EXPERIMENT_TORCH_SITE:-/data/1shared/gaojiajun/ECG_Agent/runtimes/torch-2.14.1-cu126-fjkTKW/site}"

code="$(cd "$code_link" && pwd -P)"
revision="$(git -C "$code" rev-parse HEAD)"
if ! grep -Fq 'INDEXED BY af_episode_evidence_identity' "$code/agent/repositories/projection_repository.py"; then
    printf 'The selected checkout lacks the indexed AF episode evidence query: %s\n' "$code" >&2
    exit 1
fi

if [[ "${1:-}" == "--show-runtime" ]]; then
    printf 'checkout=%s\nrevision=%s\npython=%s\ntorch_site=%s\n' "$code" "$revision" "$python" "$torch_site"
    exit 0
fi

cd "$code"
export PYTHONPATH="$code:$torch_site${PYTHONPATH:+:$PYTHONPATH}"
printf 'ECG_Agent experiment checkout: %s (%s)\n' "$code" "$revision" >&2
exec "$python" "$@"
