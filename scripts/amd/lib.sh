# Shared by the AMD build helpers (sourced, not run): where things go, --dry-run, the pinned
# checkout and the SPIRV headers. Pins are the ones the AMD configs were measured with; nova_core/docs/amd.md lists them.
NOVA_HOME=${NOVA_HOME:-$HOME/.nova}
MODELS=${MODELS_DIR:-$NOVA_HOME/models}
# Sources and build trees are scratch: only what is copied into $NOVA_HOME/bin is used.
BUILD_ROOT=${BUILD_ROOT:-${TMPDIR:-/tmp}/nova-amd-build}
LLAMACPP_SRC=${LLAMACPP_SRC:-$BUILD_ROOT/llama.cpp}
JOBS=${JOBS:-6}
# KhronosGroup/SPIRV-Headers vulkan-sdk-1.4.363.0, matching vulkan-headers and spirv-tools 1.4.363.
SPIRV_REPO=https://github.com/KhronosGroup/SPIRV-Headers.git
SPIRV_PIN=496543121ce6419f23d6fa5d7194ba66c36212d2
DRY_RUN=0
LOG=/dev/null

# parse_args "$@": takes --dry-run out, leaves the rest in ARGS.
parse_args() {
  ARGS=()
  for a in "$@"; do
    if [ "$a" = --dry-run ]; then DRY_RUN=1; else ARGS+=("$a"); fi
  done
}

# step CMD...: runs CMD into $LOG, or with --dry-run only prints it. A failure shows the log's tail and stops.
step() {
  echo "+ $*"
  [ "$DRY_RUN" = 1 ] && return 0
  echo "+ $*" >>"$LOG"
  "$@" >>"$LOG" 2>&1 || { echo "FAILED (log $LOG):"; tail -n 15 "$LOG"; exit 1; }
}

# start_log NAME: the log of this run, $NOVA_HOME/logs/NAME.log.
start_log() {
  [ "$DRY_RUN" = 1 ] && return 0
  mkdir -p "$NOVA_HOME/logs"
  LOG=$NOVA_HOME/logs/$1.log
  : >"$LOG"
}

# checkout REPO PIN DIR: DIR holds REPO at exactly PIN (a shallow fetch of that commit).
checkout() {
  local repo=$1 pin=$2 dir=$3
  if [ "$DRY_RUN" = 0 ] && [ -d "$dir/.git" ] && [ "$(git -C "$dir" rev-parse HEAD)" = "$pin" ]; then
    return 0
  fi
  step mkdir -p "$dir"
  step git -C "$dir" init -q
  step git -C "$dir" fetch -q --depth 1 "$repo" "$pin"
  step git -C "$dir" checkout -q FETCH_HEAD
  if [ "$DRY_RUN" = 0 ] && [ "$(git -C "$dir" rev-parse HEAD)" != "$pin" ]; then
    echo "$dir HEAD $(git -C "$dir" rev-parse HEAD) != pin $pin"
    exit 1
  fi
}

# spirv_headers: ggml-vulkan needs spirv/unified1/spirv.hpp. Without the system package, a pinned copy
# is installed into the scratch tree and put on CPATH and CMAKE_PREFIX_PATH, so the host is not changed.
spirv_headers() {
  [ -f /usr/include/spirv/unified1/spirv.hpp ] && return 0
  local src=$BUILD_ROOT/spirv-headers prefix=$BUILD_ROOT/spirv-headers-install
  checkout "$SPIRV_REPO" "$SPIRV_PIN" "$src"
  step cmake -S "$src" -B "$src/build" -DCMAKE_INSTALL_PREFIX="$prefix"
  step cmake --install "$src/build"
  export CPATH=$prefix/include${CPATH:+:$CPATH}
  export CMAKE_PREFIX_PATH=$prefix${CMAKE_PREFIX_PATH:+:$CMAKE_PREFIX_PATH}
}

# find_nvcc DIR...: prints the CUDA compiler, from PATH or else the first DIR holding one; without
# one it says so in one line and fails.
find_nvcc() {
  local dir
  if command -v nvcc; then return 0; fi
  for dir in "$@"; do
    [ -x "$dir/nvcc" ] && { echo "$dir/nvcc"; return 0; }
  done
  echo "cuda: no nvcc on PATH, in /opt/cuda/bin or under CUDA_HOME: install the CUDA toolkit or set CUDA_HOME" >&2
  return 1
}

# install_dir NAME: prints where build NAME goes and empties it.
install_dir() {
  OUT=$NOVA_HOME/bin/$1
  echo "install: $OUT"
  step rm -rf "$OUT"
  step mkdir -p "$OUT"
}

# copy_libs BUILD_DIR: every *.so* under BUILD_DIR into $OUT. Best effort, as in the port: a static
# build has none, and find's complaints about the tree must not stop an install that has its binary.
copy_libs() {
  echo "+ find $1 -name '*.so*' -exec cp -P {} $OUT/ ;"
  [ "$DRY_RUN" = 1 ] && return 0
  find "$1" -name '*.so*' -exec cp -P {} "$OUT/" \; 2>/dev/null || true
}

# stamp PIN VARIANT: records what was built, as the port did.
stamp() {
  echo "+ write $OUT/.built"
  [ "$DRY_RUN" = 1 ] && return 0
  echo "$1 $2 $(date -Is)" >"$OUT/.built"
}
