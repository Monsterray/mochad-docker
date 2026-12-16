import os
import socket
import socketserver
import subprocess
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "mochad-healthcheck.sh"

READY = (
    '{"ok":true,"uptime_seconds":5,"ready":true,"usb_state":"ready",'
    '"usb_connected":true}\n'
)
DISCONNECTED = (
    '{"ok":true,"uptime_seconds":5,"ready":false,"usb_state":"disconnected",'
    '"usb_connected":false}\n'
)
RECOVERING = (
    '{"ok": true, "ready": false, "usb_state": "recovering", "usb_connected": true}\n'
)
OLD_HEALTH = '{"ok":true,"usb_connected":true}\n'
NOT_OK = '{"ok":false}\n'


def make_handler(reply, delay=0.0):
    class Handler(socketserver.StreamRequestHandler):
        def handle(self) -> None:
            if self.rfile.readline() != b"health\n":
                return
            if delay:
                time.sleep(delay)
            try:
                if reply == "broadcasts":
                    while True:
                        self.wfile.write(b"Rx PL HouseUnit: D1\n")
                        time.sleep(0.05)
                if reply is not None:
                    self.wfile.write(reply.encode())
                self.rfile.read(1)  # Keep the socket open until the probe returns.
            except OSError:
                pass

    return Handler


class FakeMochad:
    """TCP server on loopback that answers `health` with a canned reply."""

    def __init__(self, reply, delay=0.0):
        class Server(socketserver.ThreadingTCPServer):
            allow_reuse_address = True
            daemon_threads = True

        self.server = Server(("127.0.0.1", 0), make_handler(reply, delay))
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True)

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.server.shutdown()
        self.server.server_close()


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def run_probe(port, **env):
    environ = {
        "PATH": os.environ["PATH"],
        "MOCHAD_BIND": "0.0.0.0",
        "MOCHAD_PORT": str(port),
        "HEALTHCHECK_TIMEOUT": "1",
    }
    environ.update(env)
    return subprocess.run(
        ["sh", str(SCRIPT)],
        env=environ,
        capture_output=True,
        text=True,
        timeout=20,
    )


class HealthcheckScriptTests(unittest.TestCase):
    def test_cold_start_requires_controller_even_with_numeric_group(self):
        # Simulate a mounted bus with an unrelated node and no matching controller.
        entrypoint = (ROOT / "mochad-entrypoint.sh").read_text()
        entrypoint = entrypoint.replace("/dev/bus/usb", "./tests")
        entrypoint = entrypoint.replace("/sys/bus/usb", "./absent-test-bus")
        entrypoint = "find() { echo unrelated-node; }\n" + entrypoint
        for group in ("auto", "912"):
            with self.subTest(group=group):
                result = subprocess.run(["sh"], input=entrypoint, text=True, cwd=ROOT,
                                        capture_output=True, env={"USB_GID": group})
                self.assertEqual(result.returncode, 66, result.stderr)
                self.assertIn("no CM15A/CM19A controller node found", result.stderr)

    def test_script_has_valid_shell_syntax(self) -> None:
        subprocess.run(["sh", "-n", str(SCRIPT)], check=True)

    def test_ready_daemon_is_healthy(self) -> None:
        with FakeMochad(READY) as server:
            result = run_probe(server.port)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("usb_state=ready", result.stdout)

    def test_controller_absent_is_healthy_by_default(self) -> None:
        with FakeMochad(DISCONNECTED) as server:
            result = run_probe(server.port)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("usb_state=disconnected", result.stdout)

    def test_require_usb_makes_absent_controller_unhealthy(self) -> None:
        for reply in (DISCONNECTED, RECOVERING):
            with self.subTest(reply=reply), FakeMochad(reply) as server:
                result = run_probe(server.port, HEALTHCHECK_REQUIRE_USB="true")
                self.assertEqual(result.returncode, 1, result.stdout)
                self.assertIn("controller not ready", result.stdout)

    def test_require_usb_passes_when_ready(self) -> None:
        with FakeMochad(READY) as server:
            result = run_probe(server.port, HEALTHCHECK_REQUIRE_USB="true")
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_require_usb_uses_usb_connected_without_ready_field(self) -> None:
        with FakeMochad(OLD_HEALTH) as server:
            result = run_probe(server.port, HEALTHCHECK_REQUIRE_USB="true")
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_daemon_reporting_not_ok_is_unhealthy(self) -> None:
        with FakeMochad(NOT_OK) as server:
            result = run_probe(server.port)
        self.assertEqual(result.returncode, 1, result.stdout)

    def test_broadcast_before_health_on_persistent_connection(self):
        for reply, expected in [(READY, 0), (DISCONNECTED, 1)]:
            with self.subTest(reply=reply), FakeMochad("Rx PL HouseUnit: D1\n" + reply) as server:
                result = run_probe(server.port, HEALTHCHECK_REQUIRE_USB="true")
                self.assertEqual(result.returncode, expected, result.stdout)

    def test_invalid_or_incomplete_health_never_falls_back(self):
        for reply in ("Invalid command\n", '{"ok":true,"ready":true\n',
                      READY.rstrip(), '{"ok":true}\n', '{"ok":1,"ready":true}\n'):
            with self.subTest(reply=reply), FakeMochad(reply) as server:
                result = run_probe(server.port)
                self.assertEqual(result.returncode, 1, result.stdout)

    def test_strict_mode_requires_positive_readiness(self):
        for fields in ('"usb_connected":true,"transfers_ready":false',
                       '"usb_connected":true,"endpoints_ready":false',
                       '"usb_connected":true,"usb_state":"recovering"',
                       '"usb_connected":true,"ready":null', '"ready":"true"',
                       '"usb_state":"ready"'):
            with self.subTest(fields=fields), FakeMochad('{"ok":true,' + fields + '}\n') as server:
                result = run_probe(server.port, HEALTHCHECK_REQUIRE_USB="true")
                self.assertEqual(result.returncode, 1, result.stdout)

    def test_rejects_conflicting_or_unbounded_settings(self):
        with FakeMochad(READY) as server:
            for settings in (dict(HEALTHCHECK_MODE="port", HEALTHCHECK_REQUIRE_USB="true"),
                             dict(HEALTHCHECK_TIMEOUT="5"), dict(HEALTHCHECK_TIMEOUT="0"),
                             dict(HEALTHCHECK_MODE="auto"), dict(HEALTHCHECK_REQUIRE_USB="typo")):
                with self.subTest(settings=settings):
                    self.assertEqual(run_probe(server.port, **settings).returncode, 1)

    def test_delayed_reply_before_deadline(self):
        with FakeMochad(READY, delay=1.6) as server:
            started = time.monotonic()
            result = run_probe(server.port, HEALTHCHECK_TIMEOUT="3")
            elapsed = time.monotonic() - started
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertLess(elapsed, 3.0)

    def test_broadcasts_do_not_extend_deadline(self):
        with FakeMochad("broadcasts") as server:
            started = time.monotonic()
            result = run_probe(server.port)
            elapsed = time.monotonic() - started
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertGreaterEqual(elapsed, 0.9)
        self.assertLess(elapsed, 2.5)

    def test_silent_persistent_peer(self):
        with FakeMochad(None) as server:
            started = time.monotonic()
            result = run_probe(server.port, HEALTHCHECK_TIMEOUT="3")
            elapsed = time.monotonic() - started
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertGreaterEqual(elapsed, 2.9)
        self.assertLess(elapsed, 5.0)

    def test_no_listener_is_unhealthy(self) -> None:
        result = run_probe(free_port())
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("not accepting connections", result.stdout)

    def test_slow_reply_is_unhealthy(self) -> None:
        with FakeMochad(READY, delay=4.0) as server:
            started = time.monotonic()
            result = run_probe(server.port)
            elapsed = time.monotonic() - started
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("did not answer", result.stdout)
        self.assertLess(elapsed, 4.0)

    def test_port_mode_only_checks_the_port(self) -> None:
        with FakeMochad(None) as server:
            result = run_probe(server.port, HEALTHCHECK_MODE="port")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(run_probe(free_port(), HEALTHCHECK_MODE="port").returncode, 1)


class HealthcheckWiringTests(unittest.TestCase):
    ENV_NAMES = (
        "HEALTHCHECK_MODE",
        "HEALTHCHECK_REQUIRE_USB",
        "HEALTHCHECK_TIMEOUT",
    )

    def test_dockerfile_installs_and_uses_script(self) -> None:
        dockerfile = (ROOT / "Dockerfile").read_text()
        self.assertIn("mochad-healthcheck.sh /usr/local/bin/mochad-healthcheck.sh", dockerfile)
        self.assertIn("CMD [\"/usr/local/bin/mochad-healthcheck.sh\"]", dockerfile)
        self.assertIn("    python3", dockerfile)
        self.assertIn("COPY mochad-healthcheck.py /usr/local/bin/mochad-healthcheck.py", dockerfile)
        self.assertNotIn("nc -z", dockerfile)
        for name in self.ENV_NAMES:
            self.assertIn(f"ENV {name}=", dockerfile)

    def test_compose_files_use_script_and_forward_settings(self) -> None:
        compose = (ROOT / "docker-compose.yml").read_text()
        debug = (ROOT / "docker-compose-debug.yml").read_text()
        for example in (compose, debug):
            self.assertIn('test: ["CMD", "/usr/local/bin/mochad-healthcheck.sh"]', example)
            self.assertNotIn("nc -z", example)
        for name in self.ENV_NAMES:
            self.assertIn(f"{name}: ${{{name}:-", compose)
            self.assertIn(f"{name}: ${{{name}:-", debug)

    def test_settings_are_documented(self) -> None:
        env_example = (ROOT / ".env.example").read_text()
        readme = (ROOT / "README.md").read_text()
        config = (ROOT / "docs" / "configuration.md").read_text()
        for name in self.ENV_NAMES:
            self.assertIn(f"{name}=", env_example)
            self.assertIn(name, readme)
            self.assertIn(name, config)


if __name__ == "__main__":
    unittest.main()
