#!/usr/bin/env bash
# Lint, format, import-direction rules, then the tests. Run from the repo root.
set -euo pipefail

RUFF_VERSION="0.17.6"
PYTHON="${PYTHON:-.venv/bin/python}"

# Nova's own files inside nova_core/, which the root ruff run excludes as upstream's.
NOVA_CORE_OWN_FILES=(
    nova_core/src/speakrail/config_moves.py
    nova_core/src/speakrail/leaks.py
    nova_core/src/speakrail/gpus.py
    nova_core/src/speakrail/gpu_stats.py
    nova_core/src/speakrail/show.py
    nova_core/src/speakrail/firstrun.py
    nova_core/src/speakrail/layout.py
    nova_core/src/speakrail/layout_migrate.py
    nova_core/src/speakrail/nova_config.py
    nova_core/src/speakrail/harness/access.py
    nova_core/src/speakrail/harness/core_tools.py
    nova_core/src/speakrail/harness/handoff_jobs.py
    nova_core/src/speakrail/harness/handoffs.py
    nova_core/src/speakrail/harness/house.py
    nova_core/src/speakrail/harness/ingress.py
    nova_core/src/speakrail/harness/phrase_render.py
    nova_core/src/speakrail/harness/dictation.py
    nova_core/src/speakrail/harness/typer.py
    nova_core/src/speakrail/harness/selection.py
    nova_core/src/speakrail/harness/voice_choice.py
    nova_core/src/speakrail/harness/default_voices.py
    nova_core/src/speakrail/harness/voice_design.py
    nova_core/src/speakrail/plugin_api
    nova_core/src/speakrail/plugins
    nova_core/tests/test_access_trust.py
    nova_core/tests/test_ingress_socket.py
    nova_core/tests/test_platform_amd.py
    nova_core/tests/test_hardware_choice.py
    nova_core/tests/test_gpus.py
    nova_core/tests/test_gpu_stats.py
    nova_core/tests/test_gpu_readings.py
    nova_core/tests/test_show.py
    nova_core/tests/test_layout.py
    nova_core/tests/test_layout_migrate.py
    nova_core/tests/test_engines_amd.py
    nova_core/tests/test_asr_bridge_utf8.py
    nova_core/tests/test_configs_amd.py
    nova_core/tests/test_leaks.py
    nova_core/tests/test_engine_config.py
    nova_core/tests/test_sd_notify.py
    nova_core/tests/test_voice_choice.py
    nova_core/tests/test_default_voices.py
    nova_core/tests/test_voice_design.py
)

if [ -z "${SPEAKRAIL_TOKENIZER_DIR:-}" ]; then
    echo "check.sh: SPEAKRAIL_TOKENIZER_DIR is not set" >&2
    exit 2
fi

uvx "ruff@${RUFF_VERSION}" check .
uvx "ruff@${RUFF_VERSION}" format --check .
# Explicit paths are linted despite the exclude; --config pins the root settings over nova_core's.
uvx "ruff@${RUFF_VERSION}" check --config pyproject.toml "${NOVA_CORE_OWN_FILES[@]}"
uvx "ruff@${RUFF_VERSION}" format --check --config pyproject.toml "${NOVA_CORE_OWN_FILES[@]}"
scripts/scrub_check.sh --tree --generic-only
"$PYTHON" scripts/import_rules.py

pytest_args=(
    -q tests nova_core/tests
    # these start real engines
    --ignore=nova_core/tests/test_run.py
    --ignore=nova_core/tests/test_control.py
    --ignore=nova_core/tests/test_gateway.py
    --ignore=nova_core/tests/test_engines.py
    --ignore=nova_core/tests/test_lifecycle.py
    --ignore=nova_core/tests/test_stack_stub.py
    # the tape audio is not in git
    --deselect=nova_core/tests/test_verify.py::test_the_shipped_tapes_are_whole
)
# Plugin tests live with their plugin; the folder does not exist until the first plugin does.
if [ -d plugins ]; then pytest_args+=(plugins); fi
PYTHONPATH=nova_core/src "$PYTHON" -m pytest "${pytest_args[@]}"
