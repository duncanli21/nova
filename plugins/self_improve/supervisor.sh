#!/usr/bin/env bash
# supervisor.sh install|sync <env file>: installs a ready self-improvement fix on the live branch,
# or rebases the live branch onto the base branch, then restarts the assistant and rolls back to the
# old head when it does not come up healthy. Started detached by improve_install (install) or the
# drawer's Sync button, or in the foreground by `plugin run self_improve sync` (sync), always
# from a snapshot of the code (snapshot.py), so a
# reset or a rebase of the live checkout cannot change the running script or the commands it calls.
#   install: persona-only job -> wait for no worker, copy the texts, done (no restart);
#            else idle wait (+ preflight) -> checks -> rebase the fix if live moved -> merge ->
#            restart + health -> installed, or reset to the old head -> rolled_back /
#            rollback_failed.
#   sync:    already current -> done; else idle wait (+ preflight) -> checks -> rebase live onto
#            the base branch (a conflict leaves live untouched) -> restart + health -> synced, or
#            the same rollback. Its outcome is in sync.json; only rollback_failed is pushed.
# Every value comes from the env file; the assistant's settings are not read here.
# Exit codes: 0 done, 1 failed or blocked, 2 usage, 3 lock held.
set -uo pipefail
USAGE="usage: supervisor.sh install|sync <env file>"
MODE=${1:-}
ENV_FILE=${2:-}
case "$MODE" in install|sync) ;; *) echo "$USAGE" >&2; exit 2 ;; esac
[ -f "$ENV_FILE" ] || { echo "$USAGE" >&2; exit 2; }
# How often the idle check runs, and for how long an install or sync waits for idle at most.
IDLE_POLL_S=15
IDLE_MAX_S=21600
# How long the server log is watched for a Traceback after the status command says healthy.
HEALTH_WAIT_S=30
# The longest a restart, status or preflight command may take: a cold start loads the models.
STEP_TIMEOUT_S=900
# The longest one `plugin run` may take: a phone push has 12 s, the rest is local.
CLI_TIMEOUT_S=120
# The longest one git command may take on the local repo.
GIT_TIMEOUT_S=300
# shellcheck source=/dev/null
. "$ENV_FILE"
export PYTHONPATH NOVA_PLUGIN_SELF_IMPROVE_ENABLED PYTHONDONTWRITEBYTECODE=1

# fd 7 is the install log as it was at the start: a log line inside a command whose output goes to
# a file, or from the exit trap run while such a redirection is active, still reaches it
exec 7>&2
log() { echo "[$(date +%T)] $*" >&7; }
now() { date +%s.%N; }
passed() {   # passed <start> <seconds>: whether <seconds> have gone by since <start>
  awk -v a="$(now)" -v s="$1" -v m="$2" 'BEGIN { exit !(a - s >= m) }'
}
g() { timeout -k 10 "$GIT_TIMEOUT_S" git -C "$LIVE_DIR" "$@"; }
cli() {   # cli <command> [args...]: a self_improve command; a refused plugin run ends the supervisor
  timeout -k 10 "$CLI_TIMEOUT_S" "$PY" -m speakrail plugin run self_improve "$@" 7>&- 9>&-
  local rc=$?
  if [ "$rc" -eq 2 ]; then log "self_improve command $1 refused (exit 2)"; exit 1; fi
  return "$rc"
}
run_setting() {   # run_setting <command line>: a configured command in the live checkout
  # fd 9 is the lock, fd 7 the install log: a server the restart starts must not keep them.
  (cd "$LIVE_DIR" && eval "timeout -k 10 $STEP_TIMEOUT_S $1") 7>&- 9>&-
}

if [ "$MODE" = install ]; then
  W=$DATA_DIR/jobs/$JOB
  # no job folder: there is no job whose state could be left behind
  [ -d "$W" ] || { log "no such job $JOB"; exit 2; }
else
  W=$DATA_DIR/sync
  mkdir -p "$W"
fi

# The job's state is only ever left `installing` while this runs: every way out records one.
# MARKED: a state was recorded; STOPPED: the reason an install that ends before its merge gives.
OLD="" CHANGED=0 STARTED=0 SETTLED=0 MARKED=0 MID_REBASE=0 STOPPED="the install stopped before it began"
# WANT: a state whose `mark` failed; the exit trap records it once more.
WANT=()
mark() { WANT=("$@"); cli mark "$JOB" "$@" && { MARKED=1; WANT=(); }; }
blocked() {   # blocked <text> <spoken> [exit code]: nothing was changed; a fix stays 'ready'
  log "BLOCKED: $1"
  if [ "$MODE" = install ]; then
    mark ready "install blocked: $1"; cli announce "$JOB" install_blocked "$2"
  fi
  exit "${3:-1}"
}
fail() {   # fail <status> <text> <spoken>: mark, announce, leave the live checkout as it is
  log "FAILED ($1): $2"; mark "$1" "$2"; cli announce "$JOB" "$1" "$3"; exit 1
}
back_to_old() {   # the live checkout reset to OLD, on its branch, and checked to be there
  local gd; gd=$(g rev-parse --absolute-git-dir) || gd=""
  # a rebase in progress leaves HEAD detached: a reset alone would look like success
  if [ -d "$gd/rebase-merge" ] || [ -d "$gd/rebase-apply" ]; then
    g rebase --abort || { log "could not abort the rebase in progress"; MID_REBASE=1; return 1; }
  fi
  if [ -n "$OLD" ] && [ -n "$gd" ] && g reset -q --hard "$OLD" \
    && [ "$(g rev-parse HEAD)" = "$OLD" ] \
    && [ "$(g symbolic-ref -q --short HEAD)" = "$LIVE_BRANCH" ]; then
    log "reset to $OLD"; return 0
  fi
  log "could not go back to $OLD"; return 1
}

# ---- start, health, and the outcomes (used by the main path and by the exit trap)
start_up() {   # start_up: UP=ok|busy|failed; exit 2 (GPU busy, a game running) is retried
  LOG_BEFORE=$(stat -c %s "$SERVER_LOG" 2>/dev/null || echo 0)
  STARTED=1
  local t0 rc; t0=$(now)
  while :; do
    run_setting "$RESTART_CMD" >> "$W/restart.log" 2>&1
    rc=$?
    log "restart exited $rc on $(g rev-parse --short HEAD)"
    if [ "$rc" -eq 0 ]; then UP=ok; return; fi
    if [ "$rc" -ne 2 ]; then UP=failed; return; fi
    if passed "$t0" "$RESTART_RETRY_MAX_S"; then UP=busy; return; fi
    sleep "$RESTART_RETRY_S"
  done
}
healthy() {   # healthy: the status command says so, then no new Traceback in the server log
  run_setting "$STATUS_CMD" >> "$W/status.log" 2>&1 || { log "status not ready"; return 1; }
  sleep "$HEALTH_WAIT_S"
  local size; size=$(stat -c %s "$SERVER_LOG" 2>/dev/null || echo 0)
  [ "$size" -lt "$LOG_BEFORE" ] && LOG_BEFORE=0   # the log was rotated
  # not a pipe: under pipefail, tail killed by SIGPIPE once grep has matched reads as no match
  if grep -q Traceback < <(tail -c +$((LOG_BEFORE + 1)) "$SERVER_LOG" 2>/dev/null); then
    log "Traceback in the server log after the restart"; return 1
  fi
}
succeeded() {
  if [ "$MODE" = sync ]; then
    cli sync_note synced "$BASE_BRANCH"; log "synced"; exit 0
  fi
  mark installed "installed and healthy"
  cli persona_install "$JOB" > "$W/persona.out" || log "persona part of the job NOT installed"
  g worktree remove --force "$WORKTREE" 2>/dev/null
  cli announce "$JOB" installed "My update is installed and I'm healthy. ${SUMMARY}"
  log "done"; exit 0
}
rolled_back() {   # rolled_back <new head's start>: the old head started and is healthy
  if [ "$1" = busy ]; then
    reason="GPU busy or a game running"
    say="I rolled my update back: I could not restart with it because the graphics card was busy or a game was running. I'm running my old self again."
  else
    reason="restart was unhealthy; rolled back and restarted fine"
    say="I tried to install my update but I came back unhealthy, so I rolled it back. I'm running my old self again. The details are in the install log."
  fi
  log "ROLLED BACK: $reason"
  if [ "$MODE" = sync ]; then
    cli sync_note rolled_back "$BASE_BRANCH" "${reason%%;*}"
  else
    mark rolled_back "$reason"; cli announce "$JOB" rolled_back "$say"
  fi
  exit 1
}
rollback_failed() {   # rollback_failed busy|failed|reset: the assistant is not running healthy
  if [ "$1" = busy ]; then
    reason="GPU busy or a game running"
    [ "$MODE" = install ] && reason="$reason; not running"
    say="I'm down: the graphics card stayed busy or a game kept running, so neither my update nor my old self could start. Please start me when the GPU is free."
  elif [ "$1" = reset ] && [ "$MODE" = sync ] && [ "$STARTED" = 0 ]; then
    # nothing was restarted, so the old server still runs; only the checkout is wrong
    reason="still running the old code; live could not be reset to it"
    [ "$MID_REBASE" = 1 ] && reason="still running the old code; live is stuck mid-rebase"
    say="I'm in trouble: my update failed and I could not go back to my old code. Please check me."
  elif [ "$1" = reset ]; then
    reason="could not go back to the old code"
    say="I'm in trouble: my update failed and I could not go back to my old code. Please check me."
  else
    reason="rolled back but restart still unhealthy"
    say="I'm in trouble: my update failed and the rollback restart did not come up healthy either. Please check me."
  fi
  log "ROLLBACK FAILED: $reason"
  if [ "$MODE" = sync ]; then
    cli sync_note rollback_failed "$BASE_BRANCH" "$reason" "$say"
  else
    mark rollback_failed "$reason"; cli announce "$JOB" rollback_failed "$say"
  fi
  exit 1
}

# Past the recorded head and before the outcome is known, the live checkout may hold code that is
# not proven: an exit for any other reason (a signal, a refused command) goes back to the old head
# and, if a restart had begun, starts it once and checks it; if that fails, it says so as a
# rollback would. An install that ends before then puts its job back to 'ready'.
on_exit() {
  # a second signal must not cut the way back short; a handler, not an ignore, so the commands
  # started from here (a restarted server) still get the default
  trap 'log "signal during the exit trap: finishing it first"' TERM INT HUP
  if [ "$CHANGED" = 1 ] && [ "$SETTLED" = 0 ]; then
    SETTLED=1
    log "stopped before the outcome: back to $OLD"
    back_to_old || rollback_failed reset
    if [ "$STARTED" = 1 ]; then
      LOG_BEFORE=$(stat -c %s "$SERVER_LOG" 2>/dev/null || echo 0)
      run_setting "$RESTART_CMD" >> "$W/restart.log" 2>&1
      local up=$?
      log "exit trap: restart on the old head exited $up"
      if [ "$up" -eq 2 ]; then rollback_failed busy; fi
      if [ "$up" -ne 0 ] || ! healthy; then rollback_failed failed; fi
    fi
    if [ "$MODE" = sync ]; then
      cli sync_note rolled_back "$BASE_BRANCH" "stopped before the outcome"
    else
      mark failed "install stopped before the outcome; back on the old head"
    fi
  elif [ "$MODE" = install ] && [ "${#WANT[@]}" -gt 0 ]; then
    log "recording ${WANT[0]} again"
    cli mark "$JOB" "${WANT[@]}" || log "could not record ${WANT[0]}"
  elif [ "$MODE" = install ] && [ "$MARKED" = 0 ]; then
    mark ready "install blocked: $STOPPED"
  fi
}
trap on_exit EXIT
trap 'exit 1' TERM INT HUP

# ---- 1. the lock: one install or sync at a time, held while it waits for idle. The sync command
# takes it before it replaces the snapshot and hands it on as LOCK_FD.
if [[ "${LOCK_FD:-}" =~ ^[0-9]+$ ]]; then
  eval "exec 9>&$LOCK_FD $LOCK_FD>&-" || blocked "could not open the install lock" "I could not install my update: I could not open my install lock. The fix is still ready."
else
  exec 9>"$DATA_DIR/install.lock" || blocked "could not open the install lock" "I could not install my update: I could not open my install lock. The fix is still ready."
fi
flock -n 9 || blocked "another install or sync is running" "I could not install my update because another install or sync was running. The fix is still ready." 3

# ---- 2. sync: nothing to do when live already holds the base branch
if [ "$MODE" = sync ]; then
  g merge-base --is-ancestor "$BASE_BRANCH" HEAD
  rc=$?
  if [ "$rc" -eq 0 ]; then cli sync_note current "$BASE_BRANCH"; log "already current"; exit 0; fi
  # 1 is "not current"; anything else is an error, not a reason to rebase and restart
  [ "$rc" -eq 1 ] || blocked "could not compare live with $BASE_BRANCH (git exit $rc)" ""
fi

# ---- 3. install: a persona-only job: no merge, no restart (persona files are read at each conversation start)
if [ "$MODE" = install ]; then
  cli needs_restart "$JOB" > "$W/needs_restart.out"
  NEEDS_RESTART=$(cat "$W/needs_restart.out")
  # A command that crashes exits 1 as a "no" does: the yes/no it prints shows that it ran.
  case "$NEEDS_RESTART" in
    yes|no) ;;
    *) STOPPED="self_improve command needs_restart failed"; log "$STOPPED"; exit 1 ;;
  esac
  cli summary "$JOB" > "$W/summary.out"
  SUMMARY=$(cut -c1-200 "$W/summary.out")
  if [ "$NEEDS_RESTART" = no ]; then
    t0=$(now)
    # a running job compares the live persona files at its end: do not change them meanwhile
    until cli worker_idle > /dev/null; do
      passed "$t0" "$IDLE_MAX_S" && blocked "a worker kept running for ${IDLE_MAX_S}s" "I could not save my personality change because another job was still running. It is still ready."
      sleep "$IDLE_POLL_S"
    done
    if cli persona_install "$JOB" > "$W/persona.out"; then
      log "persona files installed: $(tr '\n' ' ' < "$W/persona.out")"
      mark installed "persona installed, no restart needed"
      [ -n "$WORKTREE" ] && g worktree remove --force "$WORKTREE" 2>/dev/null
      cli announce "$JOB" installed "My personality text is updated. It applies from the next conversation. ${SUMMARY}"
      log "done (persona only)"; exit 0
    fi
    fail failed "persona install failed" "I could not save my personality change. The details are in the install log."
  fi
fi

# ---- 4. idle, then the preflight; a refusal waits for the next idle
t0=$(now) waiting="" refused=0
while :; do
  if cli idle "$IDLE_QUIET_S" > "$W/idle.out"; then
    [ -z "$PREFLIGHT_CMD" ] && break
    run_setting "$PREFLIGHT_CMD" >> "$W/preflight.log" 2>&1
    rc=$?
    [ "$rc" -eq 0 ] && break
    log "preflight refused (exit $rc)"; refused=1
  elif [ -z "$waiting" ]; then
    log "waiting for idle: $(cat "$W/idle.out")"; waiting=1
  fi
  if passed "$t0" "$IDLE_MAX_S"; then
    [ "$refused" = 1 ] && blocked "preflight refused" "I could not install my update because the preflight check refused. The fix is still ready."
    blocked "never became idle within ${IDLE_MAX_S}s" "I could not install my update because I was never idle. The fix is still ready."
  fi
  sleep "$IDLE_POLL_S"
done
log "idle: $(cat "$W/idle.out")"

# ---- 5. the live checkout: on the live branch, clean, and (install) the fix branch there
[ "$(g symbolic-ref --short HEAD)" = "$LIVE_BRANCH" ] || blocked "live checkout is not on $LIVE_BRANCH" "I could not install my update: my code checkout is on the wrong branch. The fix is still ready."
st=$(g status --porcelain --untracked-files=no) || blocked "could not read the live checkout's status" "I could not install my update: I could not check my code for changes. The fix is still ready."
[ -z "$st" ] || blocked "live checkout has uncommitted changes" "I could not install my update because my code has uncommitted changes. The fix is still ready."
[ "$MODE" = sync ] || g rev-parse --verify -q "$BRANCH" > /dev/null || blocked "branch $BRANCH is missing" "I could not install my update: the fix branch is missing."

record_old() {   # OLD = live's head, checked; from here on an exit goes back to it
  OLD=$(g rev-parse --verify -q HEAD) || OLD=""
  [ -n "$OLD" ] || blocked "could not read the live checkout's head" "I could not install my update: I could not read my own code's version. The fix is still ready."
  CHANGED=1
  log "recorded $LIVE_BRANCH HEAD $OLD"
}

# ---- 6. sync: live rebased onto the base branch; a conflict leaves it as it was
if [ "$MODE" = sync ]; then
  record_old
  if ! g rebase -q "$BASE_BRANCH" >> "$W/rebase.log" 2>&1; then
    mapfile -t files < <(g diff --name-only --diff-filter=U)
    # not aborted, or not back on OLD: the exit trap goes back (or says it could not)
    if ! g rebase --abort || [ "$(g rev-parse HEAD)" != "$OLD" ]; then
      log "rebase conflict, and the rebase could not be undone"; exit 1
    fi
    CHANGED=0
    log "rebase conflict: ${files[*]}"
    cli sync_note conflict "$BASE_BRANCH" "${files[@]}"
    exit 1
  fi
  log "rebased onto $BASE_BRANCH -> $(g rev-parse --short HEAD)"
fi

# ---- 7. install: the fix rebased first when live moved past its base (a sync rebased live)
if [ "$MODE" = install ] && ! g merge-base --is-ancestor "$BASE" HEAD; then
  log "live moved past the fix's base: rebasing $BRANCH"
  cli rebase_fix "$WORKTREE" "$LIVE_BRANCH" "$BASE" "$BRANCH" > "$W/rebase.out" || fail failed "outdated" "I could not install my update: it conflicts with newer changes to my code."
  # a diff that cannot be made is not a clean one
  g diff -U0 "HEAD...$BRANCH" > "$W/rebased.diff" || fail failed "a safety check failed after the rebase" "I could not install my update: a safety check failed."
  cli scan < "$W/rebased.diff" > "$W/scan-rebase.txt" || fail failed "a safety check failed after the rebase" "I could not install my update: a safety check failed."
fi

# ---- 8. install: the merge
if [ "$MODE" = install ]; then
  record_old
  echo "$OLD" > "$W/prev_head"
  if g merge-base --is-ancestor HEAD "$BRANCH"; then
    g merge --ff-only -q "$BRANCH" || { back_to_old && CHANGED=0; fail failed "fast-forward failed" "I could not install my update: the merge failed."; }
  else
    g merge --no-ff -q -m "self-improve $JOB: merge $BRANCH" "$BRANCH" || { g merge --abort 2>/dev/null; back_to_old && CHANGED=0; fail failed "merge conflict" "I could not install my update: it conflicts with newer changes to my code."; }
  fi
  log "merged -> $(g rev-parse --short HEAD)"
fi

# ---- 9. restart on the new head; anything short of healthy goes back to OLD
start_up; new=$UP
if [ "$new" = ok ] && healthy; then SETTLED=1; succeeded; fi
log "the new head did not come up healthy ($new): rolling back to $OLD"
# never restart the new head as if it were the old one
back_to_old || { SETTLED=1; rollback_failed reset; }
start_up
if [ "$UP" = ok ] && healthy; then SETTLED=1; rolled_back "$new"; fi
SETTLED=1
rollback_failed "$UP"
