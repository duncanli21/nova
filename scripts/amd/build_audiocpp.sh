#!/usr/bin/env bash
# Builds audiocpp_server from the speakrail/audio.cpp fork at the pinned commit (the one engines/audiocpp.toml pins) for
# asr/audiocpp-amd (vulkan, or cuda on an NVIDIA card) and tts/pocket-linux (cpu), with static backends. Each goes into
# $NOVA_HOME/bin/audiocpp-<cpu|vulkan|cuda> as {audiocpp_server, model_specs/, any *.so*}, the layout installer.build_audiocpp() makes.
# Usage: build_audiocpp.sh [--dry-run] [cpu] [vulkan] [cuda]   (default cpu and vulkan). JOBS (default 6); runs at nice 19.
# cuda needs nvcc (on PATH, in /opt/cuda/bin or in $CUDA_HOME/bin) and builds for CUDA_ARCH (default native: this machine's cards).
set -euo pipefail
. "$(dirname "$0")/lib.sh"
PIN=c40b5e0b5eeab8ca39f134cf60691bfc2a7c67b7
REPO=https://github.com/speakrail/audio.cpp.git
SRC=$BUILD_ROOT/audio.cpp
CUDA_ARCH=${CUDA_ARCH:-native}

parse_args "$@"
variants=("${ARGS[@]}"); [ ${#variants[@]} -eq 0 ] && variants=(cpu vulkan)
for v in "${variants[@]}"; do
  case $v in cpu | vulkan | cuda) ;; *) echo "unknown variant $v"; exit 2 ;; esac
  # before the checkout, so a machine without the toolkit fetches nothing
  if [ "$v" = cuda ]; then NVCC=$(find_nvcc /opt/cuda/bin ${CUDA_HOME:+"$CUDA_HOME/bin"}) || exit 1; fi
done

# No submodules: installer.build_audiocpp() doesn't init them either (the only one, external/audio.cpp-server-frontends,
# has a relative URL that doesn't resolve in a bare fetch).
checkout "$REPO" "$PIN" "$SRC"

for v in "${variants[@]}"; do
  VK=OFF CUDA=OFF CUDA_FLAGS=()
  [ "$v" = vulkan ] && { VK=ON; spirv_headers; }
  [ "$v" = cuda ] && { CUDA=ON; CUDA_FLAGS=("-DCMAKE_CUDA_COMPILER=$NVCC" "-DCMAKE_CUDA_ARCHITECTURES=$CUDA_ARCH"); }
  COMMON=(-G Ninja -DCMAKE_BUILD_TYPE=Release -DAUDIOCPP_MODEL_SET=custom "-DAUDIOCPP_MODELS=voxtral_realtime;pocket_tts"
    -DENGINE_ENABLE_CUDA=$CUDA -DENGINE_ENABLE_METAL=OFF -DENGINE_ENABLE_CPU_ALL_VARIANTS=OFF -DENGINE_ENABLE_NATIVE_CPU=ON
    -DENGINE_ENABLE_OPENMP=ON -DENGINE_BUILD_EXAMPLES=OFF -DENGINE_BUILD_TESTS=OFF -DENGINE_BUILD_WARMBENCH=OFF)
  start_log "build-audiocpp-$v"
  t0=$(date +%s)
  step nice -n 19 cmake -S "$SRC" -B "$SRC/build-$v" "${COMMON[@]}" -DENGINE_ENABLE_VULKAN=$VK "${CUDA_FLAGS[@]}"
  step nice -n 19 cmake --build "$SRC/build-$v" --parallel "$JOBS" --target audiocpp_server
  install_dir "audiocpp-$v"
  if [ "$DRY_RUN" = 1 ]; then
    bin="$SRC/build-$v/<audiocpp_server>"
  else
    bin=$(find "$SRC/build-$v" -name audiocpp_server -type f -perm -u+x | head -1)
  fi
  step cp "$bin" "$OUT/"
  step cp -r "$SRC/model_specs" "$OUT/"
  copy_libs "$SRC/build-$v"
  stamp "$PIN" "$v"
  if [ "$DRY_RUN" = 0 ]; then
    missing=$(ldd "$OUT/audiocpp_server" | grep -c 'not found' || true)
    libs=$(ldd "$OUT/audiocpp_server" | grep -oE 'lib(vulkan|gomp|omp|cudart|cublas)[^ ]*' | sort -u | tr '\n' ' ')
    echo "built $v in $(( $(date +%s) - t0 ))s -> $OUT ($(du -sh "$OUT" | cut -f1)); ldd missing=$missing; libs: $libs"
  fi
done
