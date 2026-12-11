#!/bin/sh
# Power the cabinet off for the ControlBlock's power switch, but only once no process holds a
# blocking shutdown inhibitor (arcade-agent holds one while apt and its writes run), so a switch
# turned off mid-upgrade waits instead of cutting power (docs/platform.md#the-power-switch).
#
# systemctl poweroff run as root by a service ignores inhibitors, and with --check-inhibitors=yes
# it also refuses while any other user is logged in, which the frontend user always is on tty1;
# so this script reads the inhibitors itself and then asks without the check.
#
# ARCADE_POWER_OFF_POLL (seconds between checks, default 5) and ARCADE_POWER_OFF_MAX_WAIT (seconds,
# default 1800; then it powers off anyway, as a wedged converge must not keep the cabinet on) are
# for tests.
set -u

poll=${ARCADE_POWER_OFF_POLL:-5}
max_wait=${ARCADE_POWER_OFF_MAX_WAIT:-1800}

# Lines of `systemd-inhibit --list` whose WHAT includes shutdown and whose MODE (last field) is block.
blockers() {
	systemd-inhibit --list --no-pager --no-legend 2>/dev/null |
		awk '$NF == "block" && /(^|[[:space:]:])shutdown([[:space:]:]|$)/'
}

waited=0
while held=$(blockers) && [ -n "$held" ]; do
	if [ "$waited" -ge "$max_wait" ]; then
		echo "power-off: still inhibited after ${waited}s, powering off anyway: $held"
		break
	fi
	if [ "$waited" -eq 0 ]; then
		echo "power-off: waiting for: $held"
	fi
	sleep "$poll"
	waited=$((waited + poll))
done
echo "power-off: powering off"
exec systemctl poweroff
