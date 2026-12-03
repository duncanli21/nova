#!/usr/bin/env bash
# Fails when added (or tracked) text matches a private pattern or a generic secret shape.
# Never prints matched text: a hit is reported as path:line and a pattern id only.
set -u
set -o pipefail
# Under a UTF-8 locale grep's `.` and bracket classes skip invalid bytes, so mixed-encoding files could hide a match.
export LC_ALL=C

usage() {
    echo "usage: scrub_check.sh (--staged | --range <A>..<B> | --tree) [--generic-only]" >&2
    exit 2
}

mode=""
range=""
generic_only=0
while [ $# -gt 0 ]; do
    case "$1" in
        --staged | --tree) mode="$1" ;;
        --range)
            [ $# -ge 2 ] || usage
            mode="$1"
            range="$2"
            shift
            ;;
        --generic-only) generic_only=1 ;;
        *) usage ;;
    esac
    shift
done
[ -n "$mode" ] || usage

pattern_file="${NOVA_SCRUB_PATTERNS:-${XDG_CONFIG_HOME:-$HOME/.config}/nova-private/scrub_patterns.txt}"
if [ "$generic_only" -eq 0 ] && { [ ! -f "$pattern_file" ] || [ ! -r "$pattern_file" ]; }; then
    echo "scrub_check: pattern file missing or unreadable (set NOVA_SCRUB_PATTERNS or use --generic-only)" >&2
    exit 2
fi

generic_names=(google-api-key openai-key github-token jwt pem-private-key)
generic_regexes=(
    'AIza[0-9A-Za-z_-]{35}'
    'sk-[A-Za-z0-9_-]{20,}'
    'gh[pousr]_[A-Za-z0-9]{36,}'
    'eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+'
    '-----BEGIN [A-Z ]*PRIVATE KEY-----'
)

work="$(mktemp -d)" || exit 2
trap 'rm -rf "$work"' EXIT
text="$work/text"
numbers="$work/numbers"
hits=0
private_regexes=()
private_labels=()

if [ "$generic_only" -eq 0 ]; then
    n=0
    while IFS= read -r line || [ -n "$line" ]; do
        n=$((n + 1))
        line="${line%$'\r'}"
        case "$line" in '' | '#'*) continue ;; esac
        private_regexes+=("$line")
        private_labels+=("pattern #$n")
    done <"$pattern_file" || exit 2
    if [ "${#private_regexes[@]}" -eq 0 ]; then
        echo "scrub_check: pattern file holds no patterns (use --generic-only to scan generic shapes only)" >&2
        exit 2
    fi
fi

# Reports every line of $text matching $1 as "$path:<line>: $2"; $numbers maps text line -> file line.
scan() {
    local regex="$1" label="$2" rc idx
    grep -a -n -E -e "$regex" "$text" >"$work/found"
    rc=$?
    if [ "$rc" -ge 2 ]; then
        echo "scrub_check: invalid pattern ($label)" >&2
        exit 2
    fi
    [ "$rc" -eq 0 ] || return 0
    while IFS=: read -r idx _; do
        echo "$path:$(sed -n "${idx}p" "$numbers"): $label"
        hits=1
    done < <(cut -d: -f1 "$work/found")
}

scan_all() {
    local i
    for i in "${!generic_regexes[@]}"; do
        scan "${generic_regexes[$i]}" "generic:${generic_names[$i]}"
    done
    for i in "${!private_regexes[@]}"; do
        scan "${private_regexes[$i]}" "${private_labels[$i]}"
    done
}

# Writes the added lines of a unified diff into $text and their new-file line numbers into $numbers.
extract_added() {
    awk -v text="$text" -v numbers="$numbers" '
        BEGIN { printf "" > text; printf "" > numbers }
        /^@@ / { s = $0; sub(/^@@ -[0-9,]+ \+/, "", s); sub(/[ ,].*/, "", s); n = s + 0; hunk = 1; next }
        hunk && /^\+/ { print substr($0, 2) >> text; print n >> numbers; n++ }
    '
}

scan_files() {
    local path
    while IFS= read -r -d '' path; do
        case "$mode" in
            --tree)
                [ -f "$path" ] || continue
                cp "$path" "$text" || exit 2
                awk '{ print NR }' "$text" >"$numbers" || exit 2
                ;;
            --staged) git diff --cached --text -U0 --no-color --no-ext-diff -- "$path" | extract_added || exit 2 ;;
            --range) git diff "$range" --text -U0 --no-color --no-ext-diff -- "$path" | extract_added || exit 2 ;;
        esac
        scan_all
    done <"$work/files"
}

case "$mode" in
    --staged) git diff --cached --name-only -z --diff-filter=ACMRT --no-renames >"$work/files" ;;
    --range) git diff "$range" --name-only -z --diff-filter=ACMRT --no-renames >"$work/files" ;;
    --tree) git ls-files -z >"$work/files" ;;
esac || exit 2

scan_files
exit "$hits"
