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
            self.rfile.readline()
            if delay:
                time.sleep(delay)
            if reply is not None:
                try:
                    self.wfile.write(reply.encode())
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
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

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

    def test_daemon_without_health_command_falls_back_to_port(self) -> None:
        with FakeMochad("Unknown command\n") as server:
            result = run_probe(server.port)
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("no health command", result.stdout)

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
        self.assertNotIn("nc -z", dockerfile)
        for name in self.ENV_NAMES:
            self.assertIn(f"ENV {name}=", dockerfile)

    def test_compose_files_use_script_and_forward_settings(self) -> None:
        compose = (ROOT / "docker-compose.yml").read_text()
        self.assertIn('test: ["CMD", "/usr/local/bin/mochad-healthcheck.sh"]', compose)
        debug = (ROOT / "docker-compose-debug.yml").read_text()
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
