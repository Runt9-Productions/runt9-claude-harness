#!/usr/bin/env bash
# Puts the quality reviewer into the replay. A profile that is not filled in, or that does not fit the reviewed change,
# is refused here, because the review has been paid for and is graded once it starts.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
repo=$1
base=${REVIEW_REPLAY_BASE:?is not set: this version needs a newer review-replay plugin}

fail() {
    echo "$*" >&2
    exit 1
}

profile=$(sed '/^<!--$/,/^-->$/d' "$here/quality-review-profile.md")
unfilled=$(awk '/^## / { section = substr($0, 4) } /<FILL IN/ { print "  " section }' <<< "$profile" | uniq)
[[ -z $unfilled ]] || fail "fill in these sections of $here/quality-review-profile.md:"$'\n'"$unfilled"

plugins=${CLAUDE_CONFIG_DIR:-$HOME/.claude}/plugins/cache
shopt -s nullglob
indexes=("$plugins"/*/lens-review/*/skills/lens-review/scripts/diff_index.py)
((${#indexes[@]} > 0)) || fail "the lens-review plugin is not installed: no marketplace under $plugins holds it"
index=$(printf '%s\n' "${indexes[@]}" | sort -V | tail -n 1)

skill=$repo/.claude/skills/quality-review
output=$repo/.claude/output/quality-review
mkdir -p "$skill" "$repo/.claude/agents" "$output"
cp "$here/SKILL.md" "$index" "$skill/"
cp "$here/quality-review.md" "$repo/.claude/agents/"
printf '%s\n' "$profile" > "$repo/.claude/quality-review-profile.md"
# Where git does not ignore this directory, the reviewer works under the home directory, which every replay shares.
echo '*' > "$output/.gitignore"

# The skill's own first step, so a pattern that does not compile or matches nothing shows before the review.
trial=$(mktemp -d)
trap 'rm -rf "$trial"' EXIT
git -C "$repo" diff "$base" HEAD > "$trial/patch.diff"
python3 "$skill/diff_index.py" index "$trial" > /dev/null
sed -n '/^# inventory.py: begin$/,/^# inventory.py: end$/p' "$skill/SKILL.md" > "$trial/inventory.py"
(cd "$repo" && python3 "$trial/inventory.py" build "$trial" .claude/quality-review-profile.md > /dev/null)
