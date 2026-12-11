#!/bin/sh
# Shown on tty1 by arcade-setup-message.service until the agent's first successful converge writes
# the file named by $1 (docs/agent.md#the-first-boot-message). Redrawn every few seconds because a
# getty on tty1 may clear the screen.
set -eu
done_file=${1:-/var/lib/arcade-agent/profile.json}
while [ ! -e "$done_file" ]; do
	printf '\033[2J\033[H'
	cat <<'TEXT'

   ARCADE

   Setting up this cabinet.

   It is installing its software and settings from the network, which takes a
   few minutes on the first start. The games appear when it is done.

   Keep it powered and connected. To follow along from another computer:
     ssh in, then: journalctl -fu arcade-agent

TEXT
	sleep 5
done
printf '\033[2J\033[H'
