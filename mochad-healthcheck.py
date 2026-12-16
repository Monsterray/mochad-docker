"""Probe one connection under one deadline, including broadcast traffic."""

import json
import os
import signal
import socket
import sys


def fail(reason):
    print(f"unhealthy: {reason}")
    sys.exit(1)


def check_health(peer, strict):
    peer.sendall(b"health\n")
    with peer.makefile("rb") as stream:
        while True:
            line = stream.readline(65536)
            if not line.endswith(b"\n"):
                fail("daemon did not answer with a complete health line")
            if not line.lstrip().startswith(b"{"):
                continue  # The main listener also broadcasts Rx and Tx events.
            try:
                reply = json.loads(line)
            except (ValueError, RecursionError):
                fail("invalid health JSON")
            if reply.get("ok") is not True:
                fail("daemon did not report ok=true")
            if not any(key in reply for key in ("ready", "usb_connected", "usb_state")):
                fail("missing health fields")
            for key in ("ready", "usb_connected", "endpoints_ready", "transfers_ready"):
                if key in reply and not isinstance(reply[key], bool):
                    fail(f"invalid health field {key}")
            state = reply.get("usb_state", "unknown")
            if not isinstance(state, str):
                fail("invalid usb_state")
            if "ready" in reply:
                ready = reply["ready"] is True
            else:
                ready = (reply.get("usb_connected") is True
                         and reply.get("endpoints_ready", True) is True
                         and reply.get("transfers_ready", True) is True
                         and reply.get("usb_state", "ready") == "ready")
            if strict and not ready:
                fail(f"controller not ready (usb_state={state})")
            print(f"healthy: daemon answered (usb_state={state} ready={str(ready).lower()})")
            return


def main():
    mode = os.getenv("HEALTHCHECK_MODE", "health")
    usb = os.getenv("HEALTHCHECK_REQUIRE_USB", "false").lower()
    strict = usb in ("true", "1", "yes", "on")
    if not strict and usb not in ("false", "0", "no", "off"):
        fail("invalid HEALTHCHECK_REQUIRE_USB")
    if mode not in ("health", "port") or (mode == "port" and strict):
        fail("invalid health mode or USB requirement")
    timeout = os.getenv("HEALTHCHECK_TIMEOUT", "3")
    if timeout not in ("1", "2", "3", "4"):
        fail("HEALTHCHECK_TIMEOUT must be 1 to 4 seconds")
    bind = os.getenv("MOCHAD_BIND", "0.0.0.0")
    host = {"0.0.0.0": "127.0.0.1", "::": "::1"}.get(bind, bind)
    port = os.getenv("MOCHAD_PORT", "1099")
    if not port.isdecimal() or len(port) > 5 or not 1 <= int(port) <= 65535:
        fail("invalid MOCHAD_PORT")

    # A socket idle timeout would restart on every broadcast.
    signal.signal(signal.SIGALRM, lambda *_: fail("daemon did not answer before deadline"))
    signal.alarm(int(timeout))
    try:
        with socket.create_connection((host, int(port))) as peer:
            if mode == "port":
                print(f"healthy: port {port} open (usb_state unknown, mode=port)")
            else:
                check_health(peer, strict)
    except OSError as exc:
        fail(f"port {port} not accepting connections or probe failed ({exc})")


if __name__ == "__main__":
    main()
