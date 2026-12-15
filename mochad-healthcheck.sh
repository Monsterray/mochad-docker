#!/bin/sh
# Keep the original probe path for Compose and existing deployments.
exec python3 -IS "$(dirname "$0")/mochad-healthcheck.py"
