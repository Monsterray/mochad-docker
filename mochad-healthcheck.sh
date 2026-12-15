#!/bin/sh
# Container health probe for mochad.
#
# Healthy means the daemon answers the read-only `health` command on the main
# TCP listener. A missing controller does not make the container unhealthy by
# default: a restart cannot attach a USB device. The USB state is printed so
# `docker inspect` shows it, and HEALTHCHECK_REQUIRE_USB=true makes it fatal.
#
# Exit 0 = healthy, 1 = unhealthy. One line of text goes to stdout.
#
# Settings (all optional):
#   MOCHAD_BIND / MOCHAD_PORT  where the main listener is
#   HEALTHCHECK_MODE           health (default) | port (plain TCP connect only)
#   HEALTHCHECK_REQUIRE_USB    false (default) | true
#   HEALTHCHECK_TIMEOUT        seconds to wait for a reply, default 3

mode="${HEALTHCHECK_MODE:-health}"
require_usb="${HEALTHCHECK_REQUIRE_USB:-false}"
timeout="${HEALTHCHECK_TIMEOUT:-3}"
port="${MOCHAD_PORT:-1099}"
bind="${MOCHAD_BIND:-0.0.0.0}"

case "$bind" in
    0.0.0.0) host=127.0.0.1 ;;
    ::) host=::1 ;;
    *) host="$bind" ;;
esac

case "$timeout" in
    '' | *[!0-9]* | 0) timeout=3 ;;
esac

port_open() {
    nc -z -w "$timeout" "$host" "$port" >/dev/null 2>&1
}

fail() {
    echo "unhealthy: $1"
    exit 1
}

if [ "$mode" = "port" ]; then
    port_open || fail "port $port not accepting connections"
    echo "healthy: port $port open (usb_state unknown, mode=port)"
    exit 0
fi

# Send `health`, read one reply line. `-q 1` (OpenBSD nc, as in the image)
# gives the daemon one second to answer after our input ends; other nc builds
# fall back to the -w idle timeout.
nc_extra=""
if nc -h 2>&1 | grep -q -e '-q'; then
    nc_extra="-q 1"
fi
# shellcheck disable=SC2086
reply="$(printf 'health\n' | nc -w "$timeout" $nc_extra "$host" "$port" 2>/dev/null | head -n 1)"
compact="$(printf '%s' "$reply" | tr -d ' \t\r')"

if [ -z "$compact" ]; then
    # No reply. Distinguish a closed port from a daemon that does not answer.
    port_open || fail "port $port not accepting connections"
    fail "daemon accepted the connection but did not answer health"
fi

case "$compact" in
    '{'*'"ok":true'*) ;;
    '{'*'"ok":false'*) fail "daemon reports ok=false" ;;
    *)
        # An answer that is not a health object: the daemon predates `health`.
        # The port is open (we just read from it), which is all it can prove.
        echo "healthy: port $port open (daemon has no health command)"
        exit 0
        ;;
esac

usb_state=unknown
case "$compact" in
    *'"usb_state":"ready"'*) usb_state=ready ;;
    *'"usb_state":"recovering"'*) usb_state=recovering ;;
    *'"usb_state":"disconnected"'*) usb_state=disconnected ;;
esac

ready=unknown
case "$compact" in
    *'"ready":true'*) ready=true ;;
    *'"ready":false'*) ready=false ;;
    *)
        # Redux with `health` but without `ready`: use the older field.
        case "$compact" in
            *'"usb_connected":true'*) ready=true ;;
            *'"usb_connected":false'*) ready=false ;;
        esac
        ;;
esac

case "$require_usb" in
    true | TRUE | True | 1 | yes | YES | on | ON)
        if [ "$ready" != "true" ]; then
            fail "controller not ready (usb_state=$usb_state)"
        fi
        ;;
esac

echo "healthy: daemon answered (usb_state=$usb_state ready=$ready)"
exit 0
