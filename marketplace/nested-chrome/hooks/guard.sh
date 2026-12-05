#!/bin/sh
# The nested-chrome hook: runs `claude-chrome guard` (from the claude-profile
# package), which reads the hook event on stdin and writes the decision.
#
# Without claude-chrome it fails closed: browser tools are denied with the
# install hint, so a missing package never lets them through (Claude Code
# older than v2.1.295 ignores onFailure, and a command that cannot start only
# shows a shell error). $1 is the hook event this entry is for.

if cc=$(command -v claude-chrome); then
	exec "$cc" guard
fi

# Read the event so Claude Code's write does not hit a closed pipe.
while IFS= read -r _; do :; done

hint='claude-chrome is not installed, so the nested-chrome plugin refuses browser tools. Ask the user to install the claude-profile package from the apt repository at https://mith.ro/go-claude-profile (or a GitHub release of mithro/go-claude-profile), which provides claude-chrome. Do not use another browser or tool instead.'

case "$1" in
PreToolUse)
	printf '{"hookSpecificOutput":{"hookEventName":"PreToolUse","permissionDecision":"deny","permissionDecisionReason":"%s"}}\n' "$hint"
	;;
SessionStart)
	printf '{"hookSpecificOutput":{"hookEventName":"SessionStart","additionalContext":"%s"}}\n' "$hint"
	;;
*)
	echo "nested-chrome: $hint" >&2
	exit 1
	;;
esac
