#!/usr/bin/env bash
# Opens (or comments on) one GitHub issue per failing workflow, assigned to the repo owner so GitHub notifies them.
# Usage: alert_failure.sh [log file]. Needs GH_TOKEN with issues: write. Close the issue once it is fixed.
set -euo pipefail

title="${GITHUB_WORKFLOW} is failing"
run_url="${GITHUB_SERVER_URL}/${GITHUB_REPOSITORY}/actions/runs/${GITHUB_RUN_ID}"

reason=""
if [[ -n "${1:-}" && -f "$1" ]]; then
  # Actions masks secrets in logs but not in issue text, so strip anything key-shaped.
  reason=$(grep -E "PICKER FAILED|^ *FAIL |Error:|refresh step\(s\) failed" "$1" | tail -n 8 \
    | sed -E 's/sk-ant-[A-Za-z0-9_-]+/[redacted]/g; s/((api_?key|token)=)[^& ]+/\1[redacted]/gI' || true)
fi
[[ -n "$reason" ]] || reason="No error line found in the log; open the run."

body=$(printf 'Run failed: %s\n\n```\n%s\n```\n' "$run_url" "$reason")

number=$(gh issue list --state open --search "\"$title\" in:title" --json number,title \
  --jq "map(select(.title == \"$title\")) | .[0].number // empty")
if [[ -n "$number" ]]; then
  gh issue comment "$number" --body "$body"
else
  gh issue create --title "$title" --body "$body" --assignee "$GITHUB_REPOSITORY_OWNER"
fi
