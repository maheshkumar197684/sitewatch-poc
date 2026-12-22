#!/bin/sh
# Runs the SiteWatch program named by the compose `command` (or `docker run ... <program>`).
set -eu

case "${1:-}" in
  sitewatch-agent | sitewatch-console | sitewatch-sim | sitewatch-enricher | sitewatch | python)
    exec "$@"
    ;;
  *)
    echo "usage: <sitewatch-agent|sitewatch-console|sitewatch-sim|sitewatch-enricher|sitewatch> [args...]" >&2
    exit 64
    ;;
esac
