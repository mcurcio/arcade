#!/bin/sh
# Shown on tty1 by arcade-setup-message.service until the cabinet is set up
# (docs/agent.md#the-first-boot-message): it stops once the agent's first successful converge writes
# the file named by $1, once the frontend runs, or once someone has logged in on the terminal ($2),
# so it never draws over EmulationStation or an admin's console. Redrawn every few seconds because a
# getty on the terminal may clear the screen.
set -eu
done_file=${1:-/var/lib/arcade-agent/profile.json}
tty=${2:-/dev/tty1}
name=${tty##*/}

someone_else_has_it() {
	systemctl is-active --quiet arcade-frontend.service && return 0
	who | awk -v t="$name" '$2 == t { found = 1 } END { exit !found }'
}

while [ ! -e "$done_file" ]; do
	someone_else_has_it && exit 0
	# Opened afresh for every redraw, since a getty starting on the terminal hangs up earlier
	# descriptors; opened write-only by a subshell, not the session leader, so tty1 never becomes
	# this unit's controlling terminal. A redraw that cannot write is skipped.
	(
		printf '\033[2J\033[H'
		cat <<'TEXT'

   ARCADE

   Setting up this cabinet.

   It is installing its software and settings from the network, which takes a
   few minutes on the first start. The games appear when it is done.

   Keep it powered and connected. To follow along from another computer:
     ssh in, then: journalctl -fu arcade-agent

TEXT
	) 2>/dev/null >"$tty" || true
	sleep 5
done
someone_else_has_it || (printf '\033[2J\033[H') 2>/dev/null >"$tty" || true
