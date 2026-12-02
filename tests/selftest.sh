#!/usr/bin/env bash
# Offline checks; no Claude installation, credentials, server or model calls.
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")/.."
export PYTHONDONTWRITEBYTECODE=1
# A running main exports its own pool; the fixtures must not see it.
unset LLM_POOL_DIR LLM_TASK_HOME LLM_POOL_HOME LLM_WORKER_CONF_DIR LLM_MAIN_MANAGED_DELEGATION LLM_MAIN_NATIVE_AGENTS
for script in plugins/local-worker/bin/* plugins/local-worker/libexec/llm-worker plugins/local-worker/libexec/_kit_env.sh; do
    bash -n "$script"
done
python3 -B -m unittest discover -s tests -p 'test_*.py' -v
