#!/usr/bin/env bash
# Speakrail LoRA (PEFT, BF16) -> the GGUF runtime adapter llm/llamacpp-amd loads, with the pinned llama.cpp's
# convert_lora_to_gguf.py (run build_llamacpp.sh venv first). --base is the config/tokenizer-only folder of the unquantized
# checkpoint that fetch_models.py fetches: a LoRA convert needs no base weights. Then checks the tensor count.
# Output: $MODELS/lora-gguf/speakrail-<m>/speakrail-<m>-lora-f16.gguf ($MODELS is MODELS_DIR or $NOVA_HOME/models).
# Usage: convert_lora.sh [--dry-run] [12b] [e4b]   (default both)
set -euo pipefail
. "$(dirname "$0")/lib.sh"
PY=$LLAMACPP_SRC/.venv/bin/python
declare -A BASE=([12b]=gemma-4-12b-it-qat-q4_0-unquantized [e4b]=gemma-4-e4b-it-qat-q4_0-unquantized)
# the tensor count of each converted adapter as measured
declare -A EXPECT=([12b]=656 [e4b]=516)

parse_args "$@"
what=("${ARGS[@]}"); [ ${#what[@]} -eq 0 ] && what=(12b e4b)
for m in "${what[@]}"; do
  [ -n "${BASE[$m]:-}" ] || { echo "unknown model $m"; exit 2; }
done

for m in "${what[@]}"; do
  out=$MODELS/lora-gguf/speakrail-$m; f=$out/speakrail-$m-lora-f16.gguf
  start_log "convert-lora-$m"
  step mkdir -p "$out"
  step nice -n 19 "$PY" "$LLAMACPP_SRC/convert_lora_to_gguf.py" --base "$MODELS/base/${BASE[$m]}" --outtype f16 \
    --outfile "$f" "$MODELS/speakrail-$m"
  [ "$DRY_RUN" = 1 ] && continue
  n=$("$PY" -I -c "import sys;sys.path.insert(0,sys.argv[2]);import gguf;print(len(gguf.GGUFReader(sys.argv[1]).tensors))" \
    "$f" "$LLAMACPP_SRC/gguf-py")
  alpha=$("$PY" -I -c "import sys;sys.path.insert(0,sys.argv[2]);import gguf;f=gguf.GGUFReader(sys.argv[1]).fields;print({k:f[k].contents() for k in f if 'adapter' in k or k=='general.architecture'})" \
    "$f" "$LLAMACPP_SRC/gguf-py")
  echo "$m: $(basename "$f") $(du -h "$f" | cut -f1), tensors $n (expect ${EXPECT[$m]}) $alpha sha256 $(sha256sum "$f" | cut -c1-16)"
  [ "$n" = "${EXPECT[$m]}" ] || { echo "TENSOR COUNT MISMATCH $m"; exit 1; }
done
