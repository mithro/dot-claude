#!/bin/sh
# The nested-chrome hook: runs `claude-chrome guard` (from the claude-profile
# package), which reads the hook event on stdin and writes the decision.
#
# Without claude-chrome it fails closed: browser tools are denied with the
# install hint, so a missing package never lets them through. (A command
# that cannot start only shows a shell error, and onFailure "Requires Claude
# Code v2.1.295 or later" per https://code.claude.com/docs/en/hooks.)
# $1 is the hook event this entry is for.

if [ -x /usr/bin/claude-chrome ]; then
	exec /usr/bin/claude-chrome guard
fi
if cc=$(command -v claude-chrome); then
	exec "$cc" guard
fi

# Read the event so Claude Code's write does not hit a closed pipe.
while IFS= read -r _; do :; done

# printf puts the hint inside JSON strings as it is: it must not contain
# a double quote or a backslash.
hint='claude-chrome is not installed, so the nested-chrome plugin refuses browser tools. Ask the user to install the claude-profile package, which provides claude-chrome, as in https://github.com/mithro/go-claude-profile#install. Do not use another browser or tool instead.'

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
