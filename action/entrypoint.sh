#!/bin/sh
# CI mode inside the gatekeeper:ci image. Reviews one PR with Claude Code, drafts only, then writes every run's
# artifact to $GATEKEEPER_CI_OUT. The server refuses post_review here; the job's token should be read-only as well.
set -eu
: "${GK_WORKSPACE:?set the workspace name}" "${GK_REPO:?set owner/name}" "${GK_PR:?set the PR number}"
: "${ANTHROPIC_API_KEY:?set ANTHROPIC_API_KEY}" "${GH_TOKEN:?set GH_TOKEN}"
export GATEKEEPER_CI=1 GATEKEEPER_CI_OUT="${GATEKEEPER_CI_OUT:-/out}"
mkdir -p "$GATEKEEPER_CI_OUT"

gh auth setup-git
git config --global --add safe.directory /work

# The machine file maps the repo to the checkout mounted at /work, unless the workflow brings its own.
machine="$GATEKEEPER_CONFIG/workspaces/$GK_WORKSPACE.yml"
if [ -n "${GK_MACHINE_FILE:-}" ]; then
	cp "/work/$GK_MACHINE_FILE" "$machine"
else
	printf 'repos:\n  %s: /work\n' "$GK_REPO" > "$machine"
fi

prompt="Review PR $GK_REPO#$GK_PR in gatekeeper workspace $GK_WORKSPACE with the gatekeeper skill, as /gatekeeper does. \
This is CI mode: nobody can answer questions, and post_review refuses. Run the review through draft_review, write \
briefing.md in the run folder, then tear the run down. ${GK_PROMPT:-}"

status=0
# shellcheck disable=SC2086 # GK_CLAUDE_ARGS is a list of flags
claude -p "$prompt" --plugin-dir /opt/gatekeeper ${GK_CLAUDE_ARGS:---permission-mode bypassPermissions} \
	> "$GATEKEEPER_CI_OUT/agent.log" 2>&1 || status=$?
gatekeeper-tools ci-export
exit "$status"
