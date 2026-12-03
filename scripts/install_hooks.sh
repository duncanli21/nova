#!/usr/bin/env bash
# Installs the pre-commit hook. --generic-only opts out of the private pattern file: the hook then
# checks only the built-in generic patterns.
set -eu

case "${1:-}" in
    "" | --generic-only) ;;
    *)
        echo "usage: install_hooks.sh [--generic-only]" >&2
        exit 2
        ;;
esac

cd "$(git rev-parse --show-toplevel)"
git config core.hooksPath .githooks
if [ "${1:-}" = "--generic-only" ]; then
    git config nova.scrubGenericOnly true
else
    git config --unset nova.scrubGenericOnly || [ $? -eq 5 ]
fi
