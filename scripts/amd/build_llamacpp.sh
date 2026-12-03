#!/usr/bin/env bash
# Builds llama.cpp at the pinned commit for llm/llamacpp-amd and llm/llamacpp-amd-e4b: llama-server, llama-quantize,
# llama-gguf-split and llama-tokenize, plus the shared libraries, into $NOVA_HOME/bin/llamacpp-<cpu|vulkan>.
# `venv` makes $LLAMACPP_SRC/.venv with gguf-py and the convert requirements, which patch_gguf_rows.py and
# convert_lora.sh run in; the cpu build gives patch_gguf_rows.py its libggml-base.so.
# Usage: build_llamacpp.sh [--dry-run] [cpu] [vulkan] [venv]   (default all three). JOBS (default 6); runs at nice 19.
set -euo pipefail
. "$(dirname "$0")/lib.sh"
PIN=1a24df163920a4744a95373d178d790b72a9bb2f
REPO=https://github.com/ggml-org/llama.cpp.git
SRC=$LLAMACPP_SRC
TARGETS=(llama-server llama-quantize llama-gguf-split llama-tokenize)

parse_args "$@"
what=("${ARGS[@]}"); [ ${#what[@]} -eq 0 ] && what=(cpu vulkan venv)
for v in "${what[@]}"; do
  case $v in cpu | vulkan | venv) ;; *) echo "unknown variant $v"; exit 2 ;; esac
done

checkout "$REPO" "$PIN" "$SRC"
for v in "${what[@]}"; do
  case $v in
  cpu | vulkan)
    VK=OFF; [ "$v" = vulkan ] && { VK=ON; spirv_headers; }
    start_log "build-llamacpp-$v"
    t0=$(date +%s)
    step nice -n 19 cmake -S "$SRC" -B "$SRC/build-$v" -G Ninja -DCMAKE_BUILD_TYPE=Release -DGGML_VULKAN=$VK \
      -DGGML_CUDA=OFF -DGGML_HIP=OFF -DGGML_NATIVE=ON -DLLAMA_CURL=OFF -DLLAMA_BUILD_TESTS=OFF \
      -DLLAMA_BUILD_EXAMPLES=OFF -DLLAMA_BUILD_SERVER=ON -DLLAMA_BUILD_UI=OFF -DLLAMA_USE_PREBUILT_UI=OFF
    step nice -n 19 cmake --build "$SRC/build-$v" --parallel "$JOBS" --target "${TARGETS[@]}"
    install_dir "llamacpp-$v"
    for t in "${TARGETS[@]}"; do step cp "$SRC/build-$v/bin/$t" "$OUT/"; done
    # launch.sh puts the build folder on LD_LIBRARY_PATH, so the binaries find these once the scratch tree is gone.
    copy_libs "$SRC/build-$v"
    stamp "$PIN" "$v"
    if [ "$DRY_RUN" = 0 ]; then
      version=$(LD_LIBRARY_PATH="$OUT" "$OUT/llama-server" --version 2>&1 | grep -E 'version|backend|built' | head -2 | tr '\n' ' ')
      missing=$(LD_LIBRARY_PATH="$OUT" ldd "$OUT/llama-server" | grep -c 'not found' || true)
      echo "built $v in $(( $(date +%s) - t0 ))s -> $OUT; $version; ldd missing=$missing"
    fi
    ;;
  venv)
    start_log build-llamacpp-venv
    [ -d "$SRC/.venv" ] || step uv venv -q --python 3.12 "$SRC/.venv"
    step uv pip install -q --python "$SRC/.venv/bin/python" \
      -r "$SRC/requirements/requirements-convert_hf_to_gguf.txt" \
      -r "$SRC/requirements/requirements-convert_lora_to_gguf.txt" -e "$SRC/gguf-py" \
      --extra-index-url https://download.pytorch.org/whl/cpu --index-strategy unsafe-best-match
    step "$SRC/.venv/bin/python" -c "import gguf, torch, safetensors, transformers"
    [ "$DRY_RUN" = 1 ] || echo "venv ok: $SRC/.venv"
    ;;
  esac
done
