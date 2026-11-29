#!/bin/bash
# ABOUTME: The hourly roster and stat refresh does not run from this script.
# ABOUTME: The admin job "Hourly live update" runs live_update on the scheduler worker.

echo "Hourly live update runs from the scheduler, not bin/liveup.sh."
exit 0
