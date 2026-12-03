# Design principles

What the project keeps to, why, and where the code checks it. Read this before changing core or
writing a plugin; the plugin rules in [plugins/_template/README.md](../plugins/_template/README.md)
apply these to a single plugin.

## The model is small, so everything it reads is shaped for predictable behaviour

The assistant's replies come from a 12B model. A model that size follows a pattern it has seen
far more reliably than it reasons about a new one, so a tool result, an error, a prompt fact or a
tool description should look the same every time the same thing happens: one fixed shape per kind
of outcome, the same keys in the same order, fixed short error phrases, and what to say or do next
in the result itself. This does not have to be perfect; it is a guideline with reasons, not a
check the loader runs, and a plugin that misses it still loads. Core keeps it for its own
results: a failed hand-off or question answers with a fixed wording from
`speakrail.plugin_api.wordings` (`tests/test_plugin_api_wordings.py`,
`test_cores_error_answers_hold_the_wordings_themselves`), and a task's result has its keys in a
fixed order (`tests/test_task_registry.py`,
`test_an_answer_comes_with_task_id_first_the_tool_and_the_elapsed_time`). Its tests compare the
exact dict where order matters.

## Core names no plugin

Core asks for what it needs by slot (helper, agent, frontier, notify and the rest) and never by a
plugin's name, so any plugin can be removed, replaced or written by someone else without a change
to core. The one exception is `config_moves.py`, whose tables tell a user where a setting that
moved into a plugin went. Enforced by `tests/test_core_names_no_plugin.py`
(`test_no_core_source_file_refers_to_a_plugin`) and by `scripts/import_rules.py`, which
`scripts/check.sh` runs (`tests/test_import_rules.py`, `test_core_importing_a_plugin_is_reported`).

## Plugins import only the plugin API

A plugin imports `speakrail.plugin_api`, the standard library and third-party packages, never
core's internals or another plugin. Core can then change its insides without breaking a plugin,
and the plugin API is the one surface to keep stable. Enforced by `scripts/import_rules.py`
(`tests/test_import_rules.py`, `test_plugin_importing_core_internals_is_reported` and
`test_plugin_importing_another_plugin_is_reported`). It catches mistakes; it is not a sandbox.

## Plugin code runs inside bounds

A spoken turn must not wait on a slow or broken plugin. A plugin tool that takes longer than
`plugin_tool_timeout_s` is answered with an error and the reply goes on; a result too large or not
JSON data is refused before anything encodes it; an exception becomes the fixed
`{"error": "failed"}`; a prompt fact over `plugin_fact_max_chars` is left out. Enforced in
`tests/test_plugins_session.py`: `test_hanging_plugin_tool_times_out_and_the_reply_goes_on`,
`test_an_oversized_result_is_refused_before_anything_encodes_it` and
`test_a_fact_over_the_size_cap_is_left_out_and_logged_once_per_plugin`.

## Nothing private in the repo or the logs

The repository is meant to be shared, and the assistant repeats what it is given. No personal or
machine-specific data is committed: the pre-commit hook (`.githooks/pre-commit`) runs
`scripts/scrub_check.sh` on what is staged and names a hit only by path and line, and
`scripts/check.sh` runs it over the tree (`tests/test_scrub_check.py`,
`test_staged_hit_fails_without_echoing_the_match`). Secrets and setting values are never echoed
(`tests/test_plugin_setting_values.py`, `test_a_wrong_value_in_a_variable_is_never_echoed`), and
the raw text of a failure reaches only its run's log record on disk, never the model or the page
(`tests/test_handoff_failures.py`, `test_the_raw_text_of_a_failure_reaches_only_its_log_record`).

## Trained shapes and prompts change only on purpose

The model was trained on particular tool declarations and prompt text, and drifts when they move.
The system prompts and tool blocks are pinned byte for byte under `tests/golden/`
(`tests/test_prompt_golden.py`, `test_the_full_system_prompt_is_pinned` and
`test_the_full_tool_block_is_pinned`), so a change to them fails the tests until the golden is
updated in a commit that says the prompt changes. Such a change is also tried with
`speakrail verify`, which plays synthetic conversations through a setup; the tests cannot tell how
the model takes new wording.
