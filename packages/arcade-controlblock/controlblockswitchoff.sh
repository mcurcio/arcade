#!/bin/sh
# Run by the ControlBlock driver when the power switch is turned off (the path is fixed in
# ControlBlockService2). arcade's handler waits for arcade-agent's converge to finish before it
# powers off (docs/platform.md#the-power-switch).
exec /usr/lib/arcade-controlblock/power-off
