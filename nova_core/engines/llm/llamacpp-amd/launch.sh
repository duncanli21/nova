#!/usr/bin/env bash
# llama-server for llm/llamacpp-amd. Slots = LORA_SLOTS + BASE_SLOTS, total ctx = slots x CTX_PER_SLOT (unified KV).
# All values come from engine.toml [params] via env. No --cache-reuse (Gemma's sliding window), --cache-ram 0 (adapter-blind).
set -euo pipefail
: "${BIN_DIR:?}" "${GGUF:?}" "${LORA:?}" "${PORT:?}"
SLOTS=$(( ${LORA_SLOTS:-2} + ${BASE_SLOTS:-0} ))
CTX=$(( SLOTS * ${CTX_PER_SLOT:-49152} ))
args=(-m "$GGUF" --lora "$LORA" --lora-init-without-apply
      --kv-unified -np "$SLOTS" -c "$CTX" --cache-ram 0 --ctx-checkpoints "${CTX_CHECKPOINTS:-64}"
      -fa "${FLASH_ATTN:-on}" -ctk "${KV_TYPE:-q8_0}" -ctv "${KV_TYPE:-q8_0}" -ub "${UBATCH:-256}" -ngl "${NGL:-99}"
      --host 127.0.0.1 --port "$PORT" --no-webui --metrics)
[ -n "${THREADS:-}" ] && args+=(-t "$THREADS")
[ "${SWA_FULL:-0}" = 1 ] && args+=(--swa-full)
# shellcheck disable=SC2206
[ -n "${EXTRA:-}" ] && args+=($EXTRA)
echo "launch: $BIN_DIR/llama-server ${args[*]}"
export LD_LIBRARY_PATH="$BIN_DIR${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
exec "$BIN_DIR/llama-server" "${args[@]}"
