# Source from an interactive zsh. Resolve the checkout at load time, the CLI at launch.
typeset -g _AGENT_RELAY_LAUNCHER="${${(%):-%x}:A:h:h}/agent-relay"
function agent-relay { "$_AGENT_RELAY_LAUNCHER" "$@"; }
function codex { agent-relay run codex "$@"; }
function claude { agent-relay run claude "$@"; }
function agy { agent-relay run agy "$@"; }
