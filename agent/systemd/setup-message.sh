#!/bin/sh
# Shown on tty1 by arcade-setup-message.service until the agent's first successful converge writes
# the file named by $1 (docs/agent.md#the-first-boot-message). Redrawn every few seconds because a
# getty on the terminal may clear the screen, and the terminal ($2) is opened afresh for every
# redraw because that getty hangs it up when it starts; a redraw that cannot write is skipped.
set -eu
done_file=${1:-/var/lib/arcade-agent/profile.json}
tty=${2:-/dev/tty1}
while [ ! -e "$done_file" ]; do
	{
		printf '\033[2J\033[H'
		cat <<'TEXT'

   ARCADE

   Setting up this cabinet.

   It is installing its software and settings from the network, which takes a
   few minutes on the first start. The games appear when it is done.

   Keep it powered and connected. To follow along from another computer:
     ssh in, then: journalctl -fu arcade-agent

TEXT
	} 2>/dev/null >"$tty" || true
	sleep 5
done
printf '\033[2J\033[H' 2>/dev/null >"$tty" || true
