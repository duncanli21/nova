#!/usr/bin/env bash
# novactl.sh: run Nova's AMD configs (docs/amd.md) with a check that the GPU is free first.
#   novactl.sh preflight [--config X] [--cpu]   read-only: builds, models, ports, GPU free? (no GPU use)
#   novactl.sh doctor [--config X]             read-only first-run check: PASS/WARN/FAIL lines, each with its one fix; starts nothing
#   novactl.sh up [--config X] [--cpu] [--force]   start nova.service and wait until Nova is ready (refuses if the GPU is busy, unless --force)
#   novactl.sh down | restart | status         stop the service | down, then up | Nova's status and the service's
#   novactl.sh service-install [--no-autostart] | service-remove   write and enable the systemd user unit for this checkout | disable, stop, delete it
#   novactl.sh autostart on|off|status         whether Nova starts with the user manager (never starts or stops her now)
#   novactl.sh install [--config X]           nova engine install for the config's engines (needs uv and the network)
#   novactl.sh dictate down|up [--raw]         hold-to-dictate (docs/configuration.md): what a key binding calls; needs [dictation] enabled and the page open and started
#   novactl.sh logs [name] | help              the service's journal, or one of Nova's logs (harness, an engine)
#   novactl.sh test [--config X] [--cpu]       engine test for the config's three engines, with its params
#   novactl.sh verify [--config X] [--cpu] [--quick]   the test tapes through the whole stack, agents faked
#   novactl.sh bench [--config X]              nova bench (GPU)
#   novactl.sh serve                           the server in the foreground (exec), with the config `up` is starting, else the last good one: what the service runs
# --config: an AMD config, shipped (amd-12b-48k, amd-e4b-48k, amd-e4b-48k-breeze) or your own in <home>/configs; without it, the `layout` (or `layout_file`) of nova.toml, else the last good `up`'s, else amd-12b-48k; one line on stderr says which and why.
# --cpu: every engine on its CPU build (not for one with none, as Breeze); skips the VRAM checks, not the game check; without --config, as the last good `up` had it.
# --force: start on a busy GPU anyway. Home: NOVA_HOME, else SPEAKRAIL_HOME, else the JSON config's home, else ~/.nova.
set -uo pipefail

REPO=$(cd "$(dirname "$0")/../.." && pwd)
PY=${NOVACTL_PYTHON:-$REPO/.venv/bin/python}
# Nova's own order (config.py nova_home), so novactl and the service it starts share one home
json_home() {
  [ -n "${SPEAKRAIL_CONFIG:-}" ] && [ -f "$SPEAKRAIL_CONFIG" ] || return 0
  "$PY" -I -c 'import json, sys; print(json.load(open(sys.argv[1])).get("home") or "")' "$SPEAKRAIL_CONFIG"
}
NOVA_HOME=${NOVA_HOME:-${SPEAKRAIL_HOME:-$(json_home)}}
export NOVA_HOME=${NOVA_HOME:-$HOME/.nova}
# the unit carries no PATH from the shell that installed it: the server finds Nova's own tools and
# the user's (uv, hermes, claude) here, before the user manager's PATH; nova.env may add more
[ "${1:-}" = serve ] && export PATH=$NOVA_HOME/bin:$HOME/.local/bin:$PATH
NOVA_ENV_FILE=${NOVA_ENV_FILE:-$NOVA_HOME/nova.env}
if [ -f "$NOVA_ENV_FILE" ]; then
  set -a
  # shellcheck disable=SC1090
  . "$NOVA_ENV_FILE"
  set +a
fi
# per-run overrides of the env file, e.g. SRCTL_SET="SPEAKRAIL_WAKE=": the port's name, which the
# settings drawer's restart passes on. `up` keeps them here for the service's `serve`, which does
# not run in the caller's environment.
SET_FILE=$NOVA_HOME/run/novactl-set
[ "${1:-}" = serve ] && [ -f "$SET_FILE" ] && SRCTL_SET=$(<"$SET_FILE")
for kv in ${SRCTL_SET:-}; do export "$kv"; done
# set only now, so a VRAM_MAX_USED_GB from the env file or SRCTL_SET counts; when set it is the
# limit for every GPU, over the ones [gpu_guard] in nova.toml gives
VRAM_MAX_USED_GB_ENV=${VRAM_MAX_USED_GB:-}
# each GPU the config uses counts as free up to its limit: the env's above, else that card's in
# [gpu_guard.max_used_gb_by_gpu], else the all-GPU one in [gpu_guard.max_used_gb], else this. A
# desktop alone (compositor, shell, browser) holds about 2 GB and a running game takes many GB, so
# 3.0 lets a bare desktop start and still catches a game.
VRAM_MAX_USED_GB_DEFAULT=3.0
GUARD_MAX_GB=$VRAM_MAX_USED_GB_DEFAULT
GUARD_BY_GPU=()
# a card with no more VRAM than this is an integrated GPU, not the one the engines run on
# (platforms/amd/detect.py's MIN_VRAM, 8 GiB)
VRAM_MIN_TOTAL_BYTES=$((8 * 1024 * 1024 * 1024))
AMD_VENDOR=0x1002
DRM=${NOVACTL_DRM:-/sys/class/drm}
NVIDIA_SMI=${NOVACTL_NVIDIA_SMI:-nvidia-smi}
# as Nova's own GPU probes (gpus.VULKANINFO_TIMEOUT_S): a hung driver must not hang the check
NVIDIA_SMI_TIMEOUT_S=${NOVACTL_NVIDIA_SMI_TIMEOUT_S:-15}
MIB=1048576
# what the last good `up` ran, so a bare `up` (the settings drawer's restart), a crash restart and
# autostart start the same config again
CONFIG_FILE=$NOVA_HOME/run/novactl-config
# the config `up` is starting: serve reads it first; it becomes CONFIG_FILE only once Nova is ready,
# and a start that fails deletes it, so a failed try never replaces the last good config
START_FILE=$NOVA_HOME/run/novactl-start
# `up --force` for the one start it asked for: serve takes it away, so an automatic restart while a
# game holds the GPU is refused
FORCE_FILE=$NOVA_HOME/run/novactl-force
DEFAULT_CONFIG=amd-12b-48k
# live Nova as a systemd user service (scripts/amd/nova.service.in, written by service-install)
SERVICE=nova.service
UNIT_FILE=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user/$SERVICE
# the unit's TimeoutStartSec, until the server says READY=1: the engines start one after another
# (the AMD ones within 180 + 180 + 300 s, their engine.toml startup_timeout_s), then the harness
# (120 s, run.py), and a new voice first renders its phrase cache, which has no bound of its own;
# as `speakrail verify` gives a stack to come up (verify.py START_TIMEOUT_S)
START_TIMEOUT_S=1800
# speakrail status's engines line (service.describe) once the stack has loaded
READY_STATUS='Engines   ready'
# enough of the journal to show why a start failed
JOURNAL_LINES=30
# `logs` without a name, as many as Nova's own `logs` shows
LOG_LINES=40
# a game in the process list (gamescope, Wine, a Steam app, Proton's launcher); by whole name, so a
# VPN or mail client with "proton" in its name is not one
GAME_PATTERN='(^| |/)(gamescope|wine64-preloader)( |$)|steam_app_[0-9]|/proton (run|waitforexitandrun)( |$)'
# Nova's own UI port when the settings do not name one
UI_PORT_DEFAULT=8080

# the layout nova.toml names (nothing when it names none)
speakrail_layout() { (cd "$REPO" && unset PYTHONHOME && PYTHONPATH=$REPO/nova_core/src "$PY" -m speakrail.layout 2>/dev/null); }

# a reader that quits after the lines it needs (live_verify.sh does) closes the pipe; bash's echo
# then prints "write error: Broken pipe" itself, so the status and verify lines go through this
say() { echo "$@" 2>/dev/null; }

usage() { echo "usage: novactl.sh COMMAND [--config X] [--cpu] [--force] [--quick]"; sed -n 3,18p "$0" | cut -c3-; }
cmd=${1:-status}; shift || true
CONFIG='' CPU=0 FORCE=0 QUICK=0 REST=() CPU_REMEMBERED=0 AUTOSTART=1
while [ $# -gt 0 ]; do
  case $1 in
    --config) [ $# -ge 2 ] || { usage; exit 2; }; CONFIG=$2; shift 2 ;;
    --cpu) CPU=1; shift ;;
    --force) FORCE=1; shift ;;
    --quick) QUICK=1; shift ;;
    --no-autostart) AUTOSTART=0; shift ;;
    *) REST+=("$1"); shift ;;
  esac
done
if [ -z "$CONFIG" ]; then
  # the second line says the last good `up` ran on the CPU, so the drawer's restart does too
  REMEMBERED_CPU='' REMEMBERED=$CONFIG_FILE
  [ "$cmd" = serve ] && [ -f "$START_FILE" ] && REMEMBERED=$START_FILE
  [ -f "$REMEMBERED" ] && { read -r CONFIG; read -r REMEMBERED_CPU; } < "$REMEMBERED"
  [ "$REMEMBERED_CPU" = cpu ] && [ "$CPU" = 0 ] && CPU=1 CPU_REMEMBERED=1
  # the layout nova.toml names wins over the remembered config, which is used only when nova.toml
  # names none: editing `layout` must take effect at the next start. When nova.toml cannot be read,
  # show_config reads the same file below and says why. The line goes to stderr: stdout is parsed.
  NAMES="nova.toml names no layout"
  LAYOUT=$(speakrail_layout) || { LAYOUT=; NAMES="nova.toml could not be read"; }
  if [ -n "$LAYOUT" ]; then
    WHY="nova.toml names it (layout or layout_file)"
    [ -n "$CONFIG" ] && [ "$CONFIG" != "$LAYOUT" ] && WHY="$WHY; the remembered last good config $CONFIG is not used"
    CONFIG=$LAYOUT
  elif [ -n "$CONFIG" ]; then
    WHY="the last good start's; $NAMES"
  else
    CONFIG=$DEFAULT_CONFIG WHY="the default; nothing is remembered and $NAMES"
  fi
  echo "novactl: config $CONFIG: $WHY" >&2
fi
# --cpu also passes --force: Nova's launch check compares the config's GPU peak with free GPU memory, but the CPU builds
# have no GPU backend compiled in, so nothing is allocated on the GPU.
params() { [ "$CPU" = 1 ] && printf '%s\n' "${CPU_PARAMS[@]}" --force; }
# the params of role $1 (0 asr, 1 tts, 2 llm), the config's and --cpu's, in the engine-level form
# (no ENGINE: prefix) of `engine test`
eparams() { local -n p=PARAMS_$1; local kv; for kv in "${p[@]}"; do printf -- '--param\n%s\n' "$kv"; done; }
ts() { date +%Y%m%d-%H%M%S; }
# prints "<used bytes> <total bytes>" of a GPU: `main` (the discrete AMD GPU Nova detects) or one a
# config's [gpu] table names (a vendor or a PCI slot); nothing, or a failing exit, if unreadable,
# with a "setup: ..." or "why: ..." line when it can say why (see nvidia_vram).
# NOVACTL_VRAM_CMD gets the card as $1.
vram() {
  if [ -n "${NOVACTL_VRAM_CMD:-}" ]; then bash -c "$NOVACTL_VRAM_CMD" vram "$1"; return; fi
  case $1 in
    main|amd) main_vram ;;
    nvidia) nvidia_vram '' ;;
    *) local slot; slot=$(full_slot "$1") || return 1
       amd_vram_at "$slot" || nvidia_vram "$slot" ;;
  esac
}
# a [gpu] PCI slot as sysfs writes it: 02:00.0 is 0000:02:00.0
full_slot() {
  local s=${1,,}
  [[ $s =~ ^[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]$ ]] && s=0000:$s
  [[ $s =~ ^[0-9a-f]{4}:[0-9a-f]{2}:[0-9a-f]{2}\.[0-7]$ ]] && echo "$s"
}
# an AMD card at this slot, by where its DRM card's device links to
amd_vram_at() {
  local card dev
  for card in "$DRM"/card*; do
    [[ ${card##*/} =~ ^card[0-9]+$ ]] || continue
    dev=$card/device
    [ "$(basename "$(readlink -f "$dev")")" = "$1" ] && [ "$(cat "$dev/vendor" 2>/dev/null)" = "$AMD_VENDOR" ] || continue
    echo "$(cat "$dev/mem_info_vram_used") $(cat "$dev/mem_info_vram_total")"
    return
  done
  return 1
}
# the NVIDIA card at this slot, or with "" the only one; nvidia-smi gives MiB and an 8-digit domain.
# A reason it cannot tell which card is printed as "why: ...", or as "setup: ..." when the config
# names the card wrongly (preflight sorts on that marker, never on the wording).
nvidia_vram() {
  local rows bus used total found=()
  rows=$(timeout "$NVIDIA_SMI_TIMEOUT_S" "$NVIDIA_SMI" --query-gpu=pci.bus_id,memory.used,memory.total \
         --format=csv,noheader,nounits 2>/dev/null) || return 1
  while IFS=', ' read -r bus used total; do
    [ -n "$bus" ] || continue
    bus=${bus,,}
    [ -z "$1" ] || [ "${bus: -12}" = "$1" ] && found+=("$used $total")
  done <<<"$rows"
  if [ -z "$1" ] && [ ${#found[@]} -gt 1 ]; then
    echo "setup: ${#found[@]} NVIDIA GPUs here: name the one in [gpu] by its PCI slot"
    return 1
  fi
  # vram asked the AMD cards first, and nvidia-smi answered: nothing is at that slot
  if [ -n "$1" ] && [ ${#found[@]} = 0 ]; then
    echo "setup: no AMD or NVIDIA GPU at $1"
    return 1
  fi
  [ ${#found[@]} = 1 ] || return 1
  read -r used total <<<"${found[0]}"
  [[ $used =~ ^[0-9]+$ && $total =~ ^[0-9]+$ ]] && echo "$((used * MIB)) $((total * MIB))"
}
main_vram() {
  # as detect.py: the AMD card (not a connector like card1-DP-1) with the most VRAM above the minimum
  local card dev total best='' best_total=0
  for card in "$DRM"/card*; do
    [[ ${card##*/} =~ ^card[0-9]+$ ]] || continue
    dev=$card/device
    [ "$(cat "$dev/vendor" 2>/dev/null)" = "$AMD_VENDOR" ] || continue
    total=$(cat "$dev/mem_info_vram_total" 2>/dev/null)
    [[ $total =~ ^[0-9]+$ ]] && (( total > VRAM_MIN_TOTAL_BYTES && total > best_total )) || continue
    best=$dev best_total=$total
  done
  [ -n "$best" ] && echo "$(cat "$best/mem_info_vram_used") $best_total"
}
# sets USED and TOTAL from vram CARD, or returns 1 when there is no whole, numeric reading (and WHY
# when the reader said why, with SETUP=1 when that is a config mistake rather than the card)
read_vram() {
  local out
  USED='' TOTAL='' WHY='' SETUP=0
  out=$(vram "$1") || {
    case $out in
      "setup: "*) WHY=${out#setup: } SETUP=1 ;;
      "why: "*) WHY=${out#why: } ;;
    esac
    return 1
  }
  read -r USED TOTAL <<<"$out"
  [[ $USED =~ ^[0-9]+$ && $TOTAL =~ ^[0-9]+$ ]]
}
gb() { awk -v b="$1" 'BEGIN{printf "%.2f", b/1e9}'; }
# Nova's CLI, read-only here (novactl's own questions); nova() below runs what the user asked for
# a caller's PYTHONPATH or PYTHONHOME could put another Python's packages ahead of the venv's
speakrail_show() { (cd "$REPO" && unset PYTHONHOME && PYTHONPATH=$REPO/nova_core/src "$PY" -m speakrail.show "$@"); }
nova() { (nova_exec "$@"); }
# Nova's CLI in place of this shell; `serve` calls it directly, so the server keeps this PID
nova_exec() { local n=(); [ "$CPU" = 1 ] && n=(nice -n 19)     # CPU stacks yield to anything else on the machine
  cd "$REPO" || exit 1
  [ -n "${NOVACTL_NOVA:-}" ] && exec "${n[@]}" "$NOVACTL_NOVA" "$@"
  unset PYTHONHOME; export PYTHONPATH=$REPO/nova_core/src
  exec "${n[@]}" "$PY" -m speakrail "$@"; }

# the config's engines, the files their manifests need, their ports and Python environments, the
# GPUs it uses with their peaks, and its voice: Nova's `config show`, so no list is kept here
show_config() {
  local out err
  err=$(mktemp "${TMPDIR:-/tmp}/novactl-show-XXXXXX")
  if ! out=$(speakrail_show --config "$CONFIG" --json "$@" 2>"$err"); then
    out=${out#Error   }
    # a name that is no config is refused as before (2); anything else is setup to fix (1), named
    case $out in
      "no config named"*) rm -f "$err"; echo "unknown config $CONFIG ($out)"; exit 2 ;;
      *) echo "config $CONFIG: $out$(cat "$err")"; rm -f "$err"; exit 1 ;;
    esac
  fi
  rm -f "$err"
  eval "$("$PY" -I -c '
import json, shlex, sys
s = json.load(sys.stdin)
roles = [s["roles"][r] for r in ("asr", "tts", "llm")]
def put(name, *items): print(name + "=(" + " ".join(shlex.quote(str(i)) for i in items) + ")")
put("PLATFORM", s["platform"])
put("ROLE_ENGINES", *(r["engine"] for r in roles))
put("NEEDS", *dict.fromkeys(n for r in roles for n in r["needs"]))
put("PY_ENGINES", *(r["engine"] for r in roles if r["python"]))
put("PY_ENVS", *(r["python"] for r in roles if r["python"]))
put("PORTS", *(p for r in roles for p in r["ports"].values()))
put("MAIN_PEAK", s["cards"][0]["peak_gib"])
put("CARDS", *(c["name"] for c in s["cards"][1:]))
put("CARD_PEAKS", *("" if c["peak_gib"] is None else c["peak_gib"] for c in s["cards"][1:]))
put("VOICE_NAME", s["voice"] or "")
put("VOICE_PINNED", int(s["voice_pinned"]))
put("GPU_ONLY", *(r["engine"] for r in roles if r["gpu_only"]))
put("MAIN_VENDOR", s["cards"][0]["vendor"] or "")
g = s.get("gpu_guard") or {}
put("GUARD_MAX_GB", g.get("max_used_gb") or "")
put("GUARD_BY_GPU", *(f"{k}={v}" for k, v in (g.get("max_used_gb_by_gpu") or {}).items()))
for i, r in enumerate(roles):
    put(f"PARAMS_{i}", *(f"{k}={v}" for k, v in r["params"].items()))
' <<<"$out")"
  ASR=${ROLE_ENGINES[0]} TTS=${ROLE_ENGINES[1]} LLM=${ROLE_ENGINES[2]}
  GUARD_MAX_GB=${GUARD_MAX_GB:-$VRAM_MAX_USED_GB_DEFAULT}
}
load_config() {
  show_config
  [ "$PLATFORM" = amd ] || { echo "unknown config $CONFIG: novactl runs AMD configs, and it is a $PLATFORM one"; exit 2; }
  # --cpu would skip the VRAM checks and pass Nova --force, yet such an engine still runs on the GPU
  [ "$CPU" = 1 ] && [ ${#GPU_ONLY[@]} -gt 0 ] && { echo "--cpu: ${GPU_ONLY[0]#*/} has no CPU build, so $CONFIG always needs the GPU"; exit 2; }
  # its voices are saved files: the environment's VOICE beats the config's, and an env file's is
  # another TTS's voice (it would answer with silence)
  [ "$VOICE_PINNED" = 1 ] && [ -n "$VOICE_NAME" ] && export VOICE=$VOICE_NAME
  # ${home} is left for Nova to expand, so the CPU builds are found under whatever home it runs with
  # shellcheck disable=SC2016
  CPU_PARAMS=(--param "$ASR:backend=cpu" --param "$ASR:audiocpp_dir=\${home}/bin/audiocpp-cpu" --param "$ASR:threads=6"
              --param "$LLM:bin_dir=\${home}/bin/llamacpp-cpu" --param "$LLM:ngl=0" --param "$LLM:threads=8")
  # what the CPU builds need instead
  [ "$CPU" = 1 ] && show_config "${CPU_PARAMS[@]}"
  return 0
}

preflight() {
  local ok=0 busy=0 x i
  echo "== preflight $CONFIG$([ "$CPU" = 1 ] && echo ' (--cpu)') (read-only)"
  # what the manifests need: builds (under <home>/bin) must run, every other file must hold something
  for x in "${NEEDS[@]}"; do
    [[ $x == "$NOVA_HOME/bin/"* ]] && { [ -x "$x" ] || { echo "  [!!] missing build $x"; ok=1; }; }
  done
  for x in "${NEEDS[@]}"; do
    [[ $x == "$NOVA_HOME/bin/"* ]] || [ -s "$x" ] || { echo "  [!!] missing $x"; ok=1; }
  done
  for i in "${!PY_ENGINES[@]}"; do
    [ -x "${PY_ENVS[$i]}" ] || { echo "  [!!] ${PY_ENGINES[$i]} is not installed: no ${PY_ENVS[$i]} (scripts/amd/novactl.sh install --config $CONFIG)"; ok=1; }
  done
  [ $ok = 0 ] && echo "  [ok] builds, models and engine environments present"
  for x in "${PORTS[@]}" "${UI_PORT:-$UI_PORT_DEFAULT}"; do
    ss -ltn "sport = :$x" | grep -q LISTEN && { echo "  [!!] port $x in use: $(ss -ltnp "sport = :$x" | awk 'NR>1{print $NF}' | head -1)"; ok=1; }
  done
  # anything not understood counts as busy: the guard must fail closed
  local number=1
  if [ "$CPU" = 0 ] && [ -n "$VRAM_MAX_USED_GB_ENV" ] &&
    ! [[ $VRAM_MAX_USED_GB_ENV =~ ^[0-9]+(\.[0-9]+)?$ ]]; then
    echo "  [!!] VRAM_MAX_USED_GB=$VRAM_MAX_USED_GB_ENV is not a number"; busy=1 number=0
  fi
  if ! read_vram main; then
    echo "  [!!] no VRAM reading from an AMD GPU with more than $(gb $VRAM_MIN_TOTAL_BYTES) GB"
    [ "$CPU" = 0 ] && busy=1
  else
    echo "  VRAM used $(gb "$USED") / $(gb "$TOTAL") GB ($CONFIG peaks at ~$MAIN_PEAK GiB)"
    [ "$CPU" = 0 ] && [ $number = 1 ] && too_full "GPU" "$USED" "$(guard_limit main "$MAIN_VENDOR")" && busy=1
  fi
  for i in "${!CARDS[@]}"; do
    x=${CARDS[$i]}
    if ! read_vram "$x"; then
      echo "  [!!] no VRAM reading from the GPU $x${WHY:+ ($WHY)}"
      # a config mistake is shown at once (1); a supervisor retries a busy GPU (2) for half an hour
      [ "$CPU" = 0 ] && { if [ "$SETUP" = 1 ]; then ok=1; else busy=1; fi; }
      continue
    fi
    echo "  VRAM used $(gb "$USED") / $(gb "$TOTAL") GB on the GPU $x${CARD_PEAKS[$i]:+ ($CONFIG peaks at ~${CARD_PEAKS[$i]} GiB there)}"
    [ "$CPU" = 0 ] && [ $number = 1 ] && too_full "GPU $x" "$USED" "$(guard_limit "$x")" && busy=1
  done
  local games; games=$(ps -eo comm,args | grep -E "$GAME_PATTERN" | grep -v grep | head -3)
  [ -n "$games" ] && { echo "  [!!] looks like a game is running"; busy=1; }
  (( ok == 0 && busy == 1 )) && ok=2
  case $ok in 0) echo "  => READY";; 1) echo "  => NOT READY (setup)";; 2) echo "  => GPU NOT FREE";; esac
  return $ok
}
# the limit that applies to a GPU: the environment's, else the card's own, else the all-GPU one;
# `$@` is every name the card goes by (its name, then the first card's vendor)
guard_limit() {
  local name pair
  [ -n "$VRAM_MAX_USED_GB_ENV" ] && { printf '%s' "$VRAM_MAX_USED_GB_ENV"; return; }
  for name in "$@"; do
    [ -n "$name" ] || continue
    for pair in "${GUARD_BY_GPU[@]}"; do
      [ "${pair%%=*}" = "$name" ] && { printf '%s' "${pair#*=}"; return; }
    done
  done
  printf '%s' "$GUARD_MAX_GB"
}
# says so and succeeds when the card read_vram just read holds more than its limit, in GB
too_full() { # label, used bytes, limit GB
  awk -v u="$2" -v m="$3" 'BEGIN{exit !(u/1e9 > m)}' || return 1
  echo "  [!!] $1 busy (> $3 GB used)"
}

# the one gate before anything that starts engines: setup problems always stop it, a busy GPU
# unless --force
guard() {
  preflight; local rc=$?
  [ $rc = 1 ] && { echo "fix setup first"; exit 1; }
  [ $rc = 2 ] && [ "$FORCE" = 0 ] && { echo "GPU not free; refusing (--force to start anyway)"; exit 2; }
  return 0
}

# verify: a fake for each agent command a plugin may run (hermes, claude), in the scratch folder
# and first on PATH; each logs one line per call to $1/fake-agent-calls and prints one success result
fake_agents() {
  local bin=$1/bin name
  mkdir -p "$bin"; : > "$1/fake-agent-calls"
  for name in hermes claude; do
    cat > "$bin/$name" <<FAKE
#!/usr/bin/env bash
echo "\$(date +%s) $name \$*" >> "$1/fake-agent-calls"
echo "Session: fake-1" >&2
echo '{"type":"result","subtype":"success","result":"fake answer","session_id":"fake-1"}'
FAKE
    chmod +x "$bin/$name"
  done
  export PATH="$bin:$PATH" NOVA_PLUGIN_HERMES_COMMAND=$bin/hermes NOVA_PLUGIN_CLAUDE_CODE_COMMAND=$bin/claude
}

# sets UNIT_LOAD, UNIT_ACTIVE, UNIT_MAIN_STATUS and UNIT_REPO (the checkout its ExecStart names)
# from systemd; fails when it does not answer
unit_show() {
  local out k v
  UNIT_LOAD='' UNIT_ACTIVE='' UNIT_MAIN_STATUS='' UNIT_REPO=''
  out=$(systemctl --user show "$SERVICE" -p LoadState -p ActiveState -p ExecMainStatus -p ExecStart) ||
    return 1
  while IFS='=' read -r k v; do
    case $k in
      LoadState) UNIT_LOAD=$v ;;
      ActiveState) UNIT_ACTIVE=$v ;;
      ExecMainStatus) UNIT_MAIN_STATUS=$v ;;
      # "{ path=<repo>/scripts/amd/novactl.sh ; argv[]=... }"
      ExecStart) [[ $v =~ path=(.*)/scripts/amd/novactl\.sh\ \; ]] && UNIT_REPO=${BASH_REMATCH[1]} ;;
    esac
  done <<<"$out"
}
installed_hint() { echo "$SERVICE is not installed: scripts/amd/novactl.sh service-install"; }
need_unit() {
  unit_show && [ "$UNIT_LOAD" = loaded ] || { installed_hint; exit 1; }
}
# the unit runs another checkout's novactl: this one's configs and code would not be what starts
same_checkout() {
  [ "$UNIT_REPO" = "$REPO" ] && return 0
  echo "$SERVICE runs $UNIT_REPO, not this checkout ($REPO)."
  echo "To run this one: scripts/amd/novactl.sh service-install, from $REPO"
  exit 1
}
autostart_state() { [ "$(systemctl --user is-enabled "$SERVICE" 2>/dev/null)" = enabled ] && echo on || echo off; }
# gives up on a start: stops the unit, so systemd does not try again by itself (Restart=) and the
# GPU is free; the try and a --force not yet used go with it, the last good config stays; says why,
# shows the journal, and exits with the code given
start_failed() {
  rm -f "$FORCE_FILE" "$START_FILE"
  systemctl --user stop "$SERVICE"
  echo "$2"
  journalctl --user -u "$SERVICE" -n "$JOURNAL_LINES" --no-pager
  exit "$1"
}
up() {
  guard
  need_unit
  same_checkout
  mkdir -p "${CONFIG_FILE%/*}" || exit 1
  # what serve starts: it reads these, not this shell's arguments
  { echo "$CONFIG"; [ "$CPU" = 0 ] || echo cpu; } > "$START_FILE"
  if [ -n "${SRCTL_SET:-}" ]; then echo "$SRCTL_SET" > "$SET_FILE"; else rm -f "$SET_FILE"; fi
  if [ "$FORCE" = 1 ]; then : > "$FORCE_FILE"; else rm -f "$FORCE_FILE"; fi
  # an earlier crash loop's start limit must not stop a start asked for by hand
  systemctl --user reset-failed "$SERVICE" 2>/dev/null
  echo "starting $SERVICE; up to $START_TIMEOUT_S s for a first start (scripts/amd/novactl.sh logs shows how it goes)"
  # Type=notify: this returns once the server has said READY=1, where it prints its ready line
  if ! systemctl --user start "$SERVICE"; then
    unit_show
    # 2 is the GPU-busy refusal or speakrail run's own refusal, as `up` returned it before
    [ "$UNIT_MAIN_STATUS" = 2 ] && start_failed 2 "$SERVICE stopped with exit 2"
    start_failed 1 "$SERVICE did not become ready (exit $UNIT_MAIN_STATUS)"
  fi
  local out
  out=$(nova status 2>&1)
  unit_show && [ "$UNIT_ACTIVE" = active ] && [[ $out == *"$READY_STATUS"* ]] ||
    start_failed 1 "$SERVICE started, but Nova's status does not say ready: $out"
  mv -f "$START_FILE" "$CONFIG_FILE" || exit 1
  echo "$out"
}
# stops the service, and a server started outside it (`speakrail start`, as novactl did before the
# service), so moving to the service needs nothing done by hand
down() {
  local rc=0
  if unit_show && [ "$UNIT_LOAD" = loaded ]; then
    same_checkout
    systemctl --user stop "$SERVICE" || rc=1
  fi
  if nova status > /dev/null 2>&1; then nova stop || rc=1; fi
  return $rc
}
# no quote, backslash, % or $ (systemd would read them) and no line break in a value written into the unit
unit_value_ok() { case $1 in *[\"\\%\$]*|*$'\n'*) return 1 ;; esac; }

# the commands that use a config learn its engines, files and GPUs first
case $cmd in preflight|up|restart|serve|install|test|verify|bench) load_config ;; esac

case $cmd in
  preflight) preflight ;;
  doctor)
    # the first-run check: read-only, and its own Python's absence is a FAIL line too, not a shell
    # error, since doctor is what a newcomer runs first
    if ! command -v "$PY" >/dev/null 2>&1; then
      echo "FAIL  python       no $PY"
      echo "                   (fix: python3.12 -m venv .venv && .venv/bin/pip install -e nova_core)"
      exit 1
    fi
    ( cd "$REPO" && unset PYTHONHOME && PYTHONPATH=$REPO/nova_core/src \
      exec "$PY" -m speakrail.firstrun --config "$CONFIG" ) ;;
  up) up ;;
  restart)
    need_unit
    down || exit 1
    up ;;
  serve)
    # The guard here, in the process itself: a service manager's restart policy reads only the main
    # process's exit, so a busy GPU (2) found on an automatic restart keeps it down.
    [ -f "$FORCE_FILE" ] && { rm -f "$FORCE_FILE"; FORCE=1; }
    guard
    mapfile -t P < <(params)
    export PYTHONUNBUFFERED=1   # the journal gets each line as it is said
    nova_exec run --config "$CONFIG" --no-bench "${P[@]}" "${REST[@]}" ;;
  service-install)
    # the unit names this checkout and this home (not this shell's PATH: serve builds its own);
    # install from another checkout to move it
    for v in "$REPO" "$NOVA_HOME"; do
      unit_value_ok "$v" || { echo "cannot write $v into a unit: no quote, backslash, % or \$ please"; exit 1; }
    done
    unit=$(<"$REPO/scripts/amd/nova.service.in") || exit 1
    unit=${unit//@REPO@/"$REPO"}; unit=${unit//@NOVA_HOME@/"$NOVA_HOME"}
    unit=${unit//@START_TIMEOUT_S@/"$START_TIMEOUT_S"}
    mkdir -p "${UNIT_FILE%/*}" && printf '%s\n' "$unit" > "$UNIT_FILE" || exit 1
    systemctl --user daemon-reload || exit 1
    if [ "$AUTOSTART" = 1 ]; then systemctl --user enable "$SERVICE" || exit 1; fi
    echo "installed $UNIT_FILE for $REPO (autostart $(autostart_state))"
    # a running server keeps the unit it was started with until it starts again
    if unit_show && [ "$UNIT_ACTIVE" = active ]; then
      echo "Nova is running: restart it with: scripts/amd/novactl.sh restart"
    else
      echo "start it with: scripts/amd/novactl.sh up"
    fi ;;
  service-remove)
    systemctl --user disable --now "$SERVICE"
    rm -f "$UNIT_FILE"
    systemctl --user daemon-reload ;;
  autostart)
    # whether Nova starts with the user manager; a crash restart (Restart=on-failure) is the unit's either way
    need_unit
    case ${REST[0]:-status} in
      on) systemctl --user enable "$SERVICE" || exit 1 ;;
      off) systemctl --user disable "$SERVICE" || exit 1 ;;
      status) ;;
      *) usage; exit 2 ;;
    esac
    echo "autostart: $(autostart_state)" ;;
  install)
    # no GPU and no guard: this only makes the engines' Python environments (uv, the network)
    failed=0
    for e in $ASR $TTS $LLM; do nova engine install "$e" || failed=1; done
    exit $failed ;;
  down) down; exit $? ;;
  status)
    nova status; rc=$?
    if ! unit_show; then say "Service   $SERVICE did not answer (systemctl --user)"
    elif [ "$UNIT_LOAD" != loaded ]; then say "Service   $SERVICE is not installed (scripts/amd/novactl.sh service-install)"
    else
      if [ "$UNIT_ACTIVE" = failed ]; then say "Service   $SERVICE failed (exit $UNIT_MAIN_STATUS)"
      else say "Service   $SERVICE $UNIT_ACTIVE"; fi
      if [ "$UNIT_REPO" = "$REPO" ]; then say "Checkout  $UNIT_REPO"
      else say "Checkout  $UNIT_REPO (this novactl is $REPO)"; fi
      say "Autostart $(autostart_state)"
    fi
    read_vram main && say "VRAM used $(gb "$USED") GB"
    exit $rc ;;
  logs)
    # the server's own output is in the journal (its old speakrail.log was `speakrail start`'s);
    # another name (harness, an engine) is one of Nova's logs
    if [ "${REST[0]:-}" = speakrail ]; then REST=("${REST[@]:1}"); fi
    if [ ${#REST[@]} -gt 0 ] && [[ ${REST[0]} != -* ]]; then nova logs "${REST[@]}"
    else journalctl --user -u "$SERVICE" -n "$LOG_LINES" --no-pager "${REST[@]}"; fi ;;
  dictate)
    # a key's edge to the open page's session: the one with the microphone. The server takes it from
    # this computer only, with the access key (from nova.env) unless the settings do not require one;
    # the key goes in a header read from a pipe, never in the arguments any user can list
    edge=${REST[0]:-}; raw=1
    [ "${REST[1]:-}" = --raw ] && raw=0
    case $edge in down|up) ;; *) echo "usage: novactl.sh dictate down|up [--raw]"; exit 2 ;; esac
    port=$(cd "$REPO" && unset PYTHONHOME && PYTHONPATH=$REPO/nova_core/src "$PY" -I -c 'from speakrail.config import CFG; print(CFG.ui_port)' 2>/dev/null) || port=$UI_PORT_DEFAULT
    out=$(curl -sS --max-time 10 -X POST -H @<(printf 'X-Access-Key: %s\n' "${SPEAKRAIL_ACCESS_KEY:-}") \
      "http://127.0.0.1:${port:-$UI_PORT_DEFAULT}/api/dictate?edge=$edge&cleanup=$raw" 2>&1) || { echo "dictate: Nova did not answer on port ${port}: $out"; exit 1; }
    case $out in *'"ok": true'*) exit 0 ;; esac
    echo "dictate: $out"; exit 1 ;;
  help) usage ;;
  test)
    out=$NOVA_HOME/logs/novactl/$(ts)-test-$CONFIG; mkdir -p "$out"; failed=0
    for i in 0 1 2; do
      e=${ROLE_ENGINES[$i]}
      mapfile -t P < <(eparams "$i")
      nova engine test "$e" "${P[@]}" >"$out/${e//\//-}.log" 2>&1 || failed=1
      echo "$e: $(grep -E 'passed' "$out/${e//\//-}.log" | tail -1)"
    done
    exit $failed ;;
  verify)
    guard
    # test tapes must never touch the household's memory, continuity, timers, tasks, settings or
    # self-improve state (all under the plugin data folder or these files), nor its Home Assistant
    VT=$(mktemp -d "${TMPDIR:-/tmp}/nova-verify-XXXXXX")
    export SPEAKRAIL_PLUGIN_DATA_DIR=$VT/plugin_data SPEAKRAIL_TASKS_FILE=$VT/tasks.json \
           SPEAKRAIL_SETTINGS=$VT/settings.json \
           NOVA_PLUGIN_HOME_ASSISTANT_URL=   # no url: the plugin stays off and lists stay per session
    # nor reach a real agent or a paid model: hermes and claude_code stay on or off as nova.toml
    # says (so the prompt matches live) but run the fakes; fireworks is paid per call, so it is off;
    # and Hermes' stop helper would run the real Hermes install named in nova.toml
    fake_agents "$VT"
    export NOVA_PLUGIN_FIREWORKS_ENABLED=false NOVA_PLUGIN_HERMES_STOP_ON_CANCEL=false
    # nor Google's paid Places: the key cannot be blanked (an empty variable does not beat
    # secrets.env) but changes no tool or prompt text, and every Google request first asks the
    # monthly counter, which the plugin treats as spent when it cannot read it: places runs on
    # OpenStreetMap, and the real counter is not touched
    mkdir -p "$SPEAKRAIL_PLUGIN_DATA_DIR/places"
    echo "verify: Google off for this run" > "$SPEAKRAIL_PLUGIN_DATA_DIR/places/google-quota.json"
    mapfile -t P < <(params)
    q=(); [ "$QUICK" = 1 ] && q=(--quick)
    nova verify --config "$CONFIG" "${q[@]}" "${P[@]}" "${REST[@]}"; rc=$?
    say "fake agent calls: $(wc -l < "$VT/fake-agent-calls")"
    exit $rc ;;
  bench)
    [ "$CPU_REMEMBERED" = 1 ] && {
      echo "bench is a GPU measurement, and the last good \`up\` ran with --cpu: pass --config $CONFIG to bench it on the GPU"
      exit 2; }
    [ "$CPU" = 1 ] && { echo "bench is a GPU measurement"; exit 2; }
    # Nova's bench starts the engines itself, so it gets the guard but not `up`
    guard
    nova bench --config "$CONFIG" "${REST[@]}" ;;
  *) usage; exit 2 ;;
esac
