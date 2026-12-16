import json
import os
import re
import subprocess
import tarfile
import tempfile
import unittest
from io import BytesIO
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class ContainerPermissionsTests(unittest.TestCase):
    def test_entrypoint_has_valid_shell_syntax(self) -> None:
        subprocess.run(
            ["sh", "-n", str(ROOT / "mochad-entrypoint.sh")],
            check=True,
        )
        subprocess.run(
            ["bash", "-n", str(ROOT / "scripts" / "validate-pinned-redux-integration.sh")],
            check=True,
        )

    def test_entrypoint_prepares_config_and_validates_usb_before_drop(self) -> None:
        entrypoint = (ROOT / "mochad-entrypoint.sh").read_text()

        self.assertIn('PUID="${PUID:-911}"', entrypoint)
        self.assertIn('PGID="${PGID:-911}"', entrypoint)
        self.assertIn('USB_GID="${USB_GID:-auto}"', entrypoint)
        self.assertIn('USB_DEBUG="${USB_DEBUG:-false}"', entrypoint)
        self.assertIn('UMASK="${UMASK:-022}"', entrypoint)
        self.assertIn("find /dev/bus/usb -type c", entrypoint)
        self.assertIn("0bc7:0001|0bc7:0002", entrypoint)
        self.assertIn("x10_nodes", entrypoint)
        self.assertIn("auto-detected USB_GID", entrypoint)
        self.assertIn('su-exec "$runtime_user"', entrypoint)
        self.assertIn('exec su-exec "$runtime_user" "$@"', entrypoint)
        self.assertNotIn("chown -R \"$PUID:$PGID\" /usr/local", entrypoint)

    def test_compose_uses_usb_cgroup_rule_not_privileged_mode(self) -> None:
        compose = (ROOT / "docker-compose.yml").read_text()

        self.assertIn("/dev/bus/usb:/dev/bus/usb", compose)
        self.assertIn('"c 189:* rw"', compose)
        self.assertIn("USB_GID:", compose)
        self.assertIn("${USB_GID:-auto}", compose)
        self.assertNotIn("privileged: true", compose)
        self.assertNotIn("SYS_ADMIN", compose)
        self.assertNotIn("SYS_RAWIO", compose)

    def test_compose_runtime_hardening(self) -> None:
        for name in ("docker-compose.yml", "docker-compose-debug.yml"):
            with self.subTest(compose=name):
                lines = (ROOT / name).read_text().splitlines()
                self.assertIn('    security_opt: ["no-new-privileges:true"]', lines)
                self.assertIn("    cap_drop: [ALL]", lines)
                self.assertIn("    cap_add: [CHOWN, DAC_OVERRIDE, SETGID, SETUID, KILL]", lines)
                self.assertIn("    pids_limit: 128", lines)
                self.assertIn("    mem_limit: 256m", lines)
                self.assertNotIn("    privileged: true", lines)

    def test_every_compose_file_uses_rw_cgroup_rule_and_forwards_log_level(self) -> None:
        for name in ("docker-compose.yml", "docker-compose-debug.yml"):
            compose = (ROOT / name).read_text()
            self.assertIn('"c 189:* rw"', compose, name)
            self.assertNotIn("rwm", compose, name)
            self.assertIn("MOCHAD_LOG_LEVEL: ${MOCHAD_LOG_LEVEL:-info}", compose, name)
        self.assertIn("MOCHAD_LOG_LEVEL=", (ROOT / ".env.example").read_text())

    def test_entrypoint_edge_cases_are_not_swallowed(self) -> None:
        entrypoint = (ROOT / "mochad-entrypoint.sh").read_text()

        self.assertNotIn("|| true\n    fi\n\n    usb_group", entrypoint)
        self.assertNotIn('addgroup "$runtime_user"', entrypoint)
        self.assertIn("add_to_group", entrypoint)
        self.assertIn('! -user "$PUID" -o ! -group "$PGID"', entrypoint)
        self.assertNotIn('= "true"', entrypoint)
        self.assertIn('mochad_bool_enabled "${MOCHAD_SHOW_VERSION:-false}"', entrypoint)
        self.assertIn('mochad_bool_enabled "${MOCHAD_SHOW_HELP:-false}"', entrypoint)

    def run_prepare(self, **settings):
        definitions = (ROOT / "mochad-entrypoint.sh").read_text().split("\ndetect_x10_nodes\n")[0]
        with tempfile.TemporaryDirectory() as tmp:
            chown = Path(tmp) / "chown"
            chown.write_text('#!/bin/sh\necho "$@" >> calls\nexit "$CHOWN_STATUS"\n')
            chown.chmod(0o755)
            for name in ("correct", "wrong owner", "wrong group"):
                (Path(tmp) / name).touch()
            env = dict(PATH=tmp + os.pathsep + os.environ["PATH"], USB_GID="912",
                       MEMBERS="primary usb", ADD_STATUS="0", CHOWN_STATUS="0", TREE="correct")
            env.update(settings)
            result = subprocess.run(["sh"], cwd=tmp, env=env, capture_output=True, text=True,
                                    input=definitions + r"""
mkdir() { :; }
id() { if [ "$1" = -u ]; then echo 0; else echo "$MEMBERS"; fi; }
name_for_uid() { echo app; }
name_for_gid() { if [ "$1" = 911 ]; then echo primary; else echo usb; fi; }
addgroup() { echo "add $*" >> calls; return "$ADD_STATUS"; }
find() {
    [ "$TREE" != failed ] || return 1
    # Substitute simulated ownership, retaining the real find actions.
    while [ "$1" != ')' ]; do shift; done
    shift
    command find . -name "$TREE" "$@"
}
prepare_runtime_user
""")
            calls = Path(tmp) / "calls"
            return result, sorted(calls.read_text().splitlines()) if calls.exists() else []

    def test_prepare_correct_and_mixed_trees(self):
        result, calls = self.run_prepare(TREE="none")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, [])
        result, calls = self.run_prepare(TREE="wrong *", MEMBERS="primary")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, ["-h 911:911 ./wrong group", "-h 911:911 ./wrong owner",
                                 "add app usb"])

    def test_prepare_reports_failures(self):
        for settings, message in [
            (dict(TREE="failed"), "could not scan"),
            (dict(TREE="wrong *", CHOWN_STATUS="1"), "could not correct"),
            (dict(MEMBERS="primary", ADD_STATUS="1"), "could not add"),
        ]:
            with self.subTest(settings=settings):
                result, _ = self.run_prepare(**settings)
                self.assertEqual(result.returncode, 70, result.stderr)
                self.assertIn(message, result.stderr)
                self.assertNotIn("prepared /config", result.stdout)

    def test_dockerfile_installs_separate_license_trees(self) -> None:
        dockerfile = (ROOT / "Dockerfile").read_text()

        self.assertIn("/usr/share/licenses/mochad-docker", dockerfile)
        self.assertIn("/usr/share/licenses/mochad-redux", dockerfile)
        self.assertIn("COPY LICENSE.md /usr/share/licenses/mochad-docker/LICENSE.md", dockerfile)
        self.assertIn("/tmp/runtime-licenses/mochad-redux/", dockerfile)
        self.assertIn("lineage_source=docs/research/source-lineage.md", dockerfile)
        self.assertIn(
            "/tmp/install/usr/local/share/mochad-redux/templates/"
            "91-usb-x10-controllers.rules.in",
            dockerfile,
        )
        self.assertNotIn("/src/udev/", dockerfile)
        self.assertNotIn("/src/systemd/", dockerfile)
        self.assertIn('org.opencontainers.image.licenses="MIT AND GPL-3.0-or-later"', dockerfile)

    def test_dockerfile_uses_a_runtime_libusb_package_and_configurable_base(self) -> None:
        dockerfile = (ROOT / "Dockerfile").read_text()

        self.assertIn("ARG ALPINE_BASE_IMAGE=alpine:3.22", dockerfile)
        self.assertIn("FROM ${ALPINE_BASE_IMAGE} AS builder", dockerfile)
        self.assertIn("FROM ${ALPINE_BASE_IMAGE}", dockerfile)
        runtime_stage = dockerfile.split("# Runtime Stage", maxsplit=1)[1]
        self.assertIn("    libusb", runtime_stage)
        self.assertNotIn("libusb-dev", runtime_stage)

    def test_release_workflow_builds_the_resolved_redux_revision(self) -> None:
        workflow = (ROOT / ".github" / "workflows" / "release-image.yml").read_text()

        self.assertIn("MOCHAD_REF=${{ steps.release-meta.outputs.redux_sha }}", workflow)
        self.assertIn('redux_ref="v$version"', workflow)
        self.assertIn('git clone --depth 1 --branch "$redux_ref"', workflow)
        self.assertIn('[ "$redux_version" != "$version" ]', workflow)
        self.assertIn("MOCHAD_REDUX_REVISION=${{ steps.release-meta.outputs.redux_sha }}", workflow)
        self.assertIn("ALPINE_BASE_IMAGE=docker.io/library/alpine@${{ steps.release-meta.outputs.alpine_digest }}", workflow)
        self.assertIn("REQUIRE_AUDITED_SOURCE=true", workflow)

    def test_ci_supports_exact_pinned_redux_integration(self) -> None:
        workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text()

        self.assertIn("workflow_dispatch:", workflow)
        self.assertIn("mochad_repository:", workflow)
        self.assertIn("mochad_ref:", workflow)
        self.assertIn("redux_repository=$MOCHAD_REPOSITORY", workflow)
        self.assertIn("validate-pinned-redux-integration.sh", workflow)

    def test_packaging_version_surfaces_match_canonical_version(self) -> None:
        version = (ROOT / "VERSION").read_text().strip()

        self.assertEqual("0.4.0", version)
        expected_content = {
            "Dockerfile": "ARG IMAGE_VERSION",
            "docker-compose.yml": "IMAGE_VERSION: ${IMAGE_VERSION:?set IMAGE_VERSION or use --env-file release/versions.env}",
            ".env.example": f"IMAGE_VERSION={version}",
            "README.md": "[VERSION](VERSION)",
        }
        for relative_path, expected in expected_content.items():
            with self.subTest(path=relative_path):
                self.assertIn(expected, (ROOT / relative_path).read_text())

        changelog = (ROOT / "CHANGELOG.md").read_text()
        self.assertRegex(
            changelog,
            rf"(?m)^## \[{re.escape(version)}\] - "
            r"(?:Unreleased|[0-9]{4}-[0-9]{2}-[0-9]{2})$",
        )

        versions_env = (ROOT / "release" / "versions.env").read_text()
        self.assertIn(f"IMAGE_VERSION={version}", versions_env)
        self.assertRegex(versions_env, r"(?m)^MOCHAD_SOURCE_SHA=[0-9a-f]{40}$")
        self.assertRegex(versions_env, r"(?m)^ALPINE_IMAGE=.*@sha256:[0-9a-f]{64}$")

        readme = (ROOT / "README.md").read_text()
        self.assertIn("ghcr.io/monsterray/mochad-docker:0.4.0", readme)

    def test_version_contract_scripts_and_runtime_metadata_are_present(self) -> None:
        dockerfile = (ROOT / "Dockerfile").read_text()

        self.assertIn("/usr/share/mochad-docker/build-info.json", dockerfile)
        for relative_path in (
            "scripts/validate/version-consistency.sh",
            "scripts/release/prepare-release.sh",
            "scripts/release/prepare-next-dev.sh",
            "scripts/release/sync-version-files.sh",
            "docs/compatibility.md",
        ):
            with self.subTest(path=relative_path):
                self.assertTrue((ROOT / relative_path).is_file())

    def test_release_validator_accepts_only_exact_version_tag(self) -> None:
        validator = ROOT / "scripts" / "validate-release.sh"

        with tempfile.TemporaryDirectory() as temporary_directory:
            notes_path = Path(temporary_directory) / "release-notes.md"
            release_changelog = Path(temporary_directory) / "CHANGELOG.md"
            release_changelog.write_text(
                re.sub(
                    r"(?m)^## \[0\.4\.0\] - .+$",
                    "## [0.4.0] - 2026-07-16",
                    (ROOT / "CHANGELOG.md").read_text(),
                    count=1,
                )
            )
            release_env = {**os.environ, "CHANGELOG_FILE": str(release_changelog)}
            result = subprocess.run(
                [str(validator), "v0.4.0", str(notes_path)],
                env=release_env,
                check=True,
                capture_output=True,
                text=True,
            )

            self.assertEqual("0.4.0", result.stdout.strip())
            notes = notes_path.read_text()
            self.assertIn("### Added", notes)
            self.assertIn("### Changed", notes)
            self.assertIn("### Fixed", notes)
            self.assertNotIn("## [Unreleased]", notes)

            for invalid_tag in ("0.4.0", "v0.4", "v0.4.1", "v00.4.0", "v0.4.0-rc1"):
                with self.subTest(tag=invalid_tag):
                    rejected = subprocess.run(
                        [str(validator), invalid_tag],
                        capture_output=True,
                        text=True,
                    )
                    self.assertNotEqual(0, rejected.returncode)

            malformed_version = Path(temporary_directory) / "VERSION.invalid"
            malformed_version.write_text("00.4.0\n")
            invalid_version_env = {**os.environ, "VERSION_FILE": str(malformed_version)}
            rejected_version = subprocess.run(
                [str(validator), "v00.4.0"],
                env=invalid_version_env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(0, rejected_version.returncode)

            missing_section = Path(temporary_directory) / "CHANGELOG.invalid.md"
            missing_section.write_text("# Changelog\n\n## [Unreleased]\n")
            missing_section_env = {**os.environ, "CHANGELOG_FILE": str(missing_section)}
            rejected_changelog = subprocess.run(
                [str(validator), "v0.4.0"],
                env=missing_section_env,
                capture_output=True,
                text=True,
            )
            self.assertNotEqual(0, rejected_changelog.returncode)

    def test_release_workflow_publishes_before_idempotent_release(self) -> None:
        workflow = (ROOT / ".github" / "workflows" / "release-image.yml").read_text()

        self.assertIn("contents: write", workflow)
        self.assertIn('[ "$GITHUB_EVENT_NAME" = "push" ]', workflow)
        self.assertIn('scripts/validate-release.sh "$GITHUB_REF_NAME"', workflow)
        self.assertIn('git merge-base --is-ancestor "$GITHUB_SHA" origin/master', workflow)
        self.assertIn("if: steps.release-meta.outputs.publish == 'true'", workflow)
        self.assertIn("push: ${{ steps.release-meta.outputs.publish == 'true' }}", workflow)
        self.assertIn('gh release view "$RELEASE_TAG"', workflow)
        self.assertIn('gh release edit "$RELEASE_TAG"', workflow)
        self.assertIn('gh release create "$RELEASE_TAG"', workflow)
        self.assertIn("GH_REPO: ${{ github.repository }}", workflow)
        self.assertIn("/tmp/release-create.err", workflow)
        self.assertIn('--notes-file "$RELEASE_NOTES"', workflow)
        self.assertIn("--verify-tag", workflow)
        self.assertIn("--latest", workflow)
        self.assertNotIn("--prerelease", workflow)
        # Pinned to a commit SHA (AUDIT.md #15); search for the pin plus
        # its trailing version comment rather than the bare tag.
        build_push_match = re.search(
            r"uses: docker/build-push-action@[0-9a-f]{40} # v7", workflow
        )
        self.assertIsNotNone(build_push_match)
        self.assertLess(
            build_push_match.start(),
            workflow.index("name: Create or update GitHub Release"),
        )

    def test_workflows_use_current_docker_action_majors(self) -> None:
        workflows = (ROOT / ".github" / "workflows").glob("*.yml")
        content = "\n".join(path.read_text() for path in workflows)

        self.assertNotIn("docker/setup-qemu-action@v3", content)
        self.assertNotIn("docker/setup-buildx-action@v3", content)
        self.assertNotIn("docker/build-push-action@v6", content)
        self.assertNotIn("docker/login-action@v3", content)
        # Pinned to commit SHAs (AUDIT.md #15); each assertion below
        # matches the pin plus its trailing version comment, since the
        # bare tag no longer appears as its own substring.
        self.assertRegex(content, r"docker/setup-qemu-action@[0-9a-f]{40} # v4")
        self.assertRegex(content, r"docker/setup-buildx-action@[0-9a-f]{40} # v4")
        self.assertRegex(content, r"docker/build-push-action@[0-9a-f]{40} # v7")
        self.assertRegex(content, r"docker/login-action@[0-9a-f]{40} # v4")
        self.assertNotIn("--format '{{ .Digest }}'", content)
        self.assertIn("--format '{{ .Manifest.Digest }}'", content)
        self.assertIn("--output type=oci,dest=/tmp/mochad-ci-index.tar", content)
        self.assertNotIn("localhost:5000/x10-mochad:ci-index", content)

    def test_oci_archive_validator_reads_platforms_from_image_configs(self) -> None:
        with tempfile.TemporaryDirectory() as temporary_directory:
            archive_path = Path(temporary_directory) / "image.tar"
            blobs = {
                "blobs/sha256/nested-index": {
                    "schemaVersion": 2,
                    "manifests": [
                        {"digest": "sha256:amd64-manifest"},
                        {"digest": "sha256:arm64-manifest"},
                    ],
                },
                "blobs/sha256/amd64-manifest": {"config": {"digest": "sha256:amd64-config"}},
                "blobs/sha256/arm64-manifest": {"config": {"digest": "sha256:arm64-config"}},
                "blobs/sha256/amd64-config": {"os": "linux", "architecture": "amd64"},
                "blobs/sha256/arm64-config": {"os": "linux", "architecture": "arm64"},
            }
            index = {
                "schemaVersion": 2,
                "manifests": [
                    {"digest": "sha256:nested-index"},
                ],
            }

            with tarfile.open(archive_path, "w") as archive:
                for name, data in {"index.json": index, **blobs}.items():
                    encoded = json.dumps(data).encode()
                    member = tarfile.TarInfo(name)
                    member.size = len(encoded)
                    archive.addfile(member, fileobj=BytesIO(encoded))

            result = subprocess.run(
                [str(ROOT / "scripts" / "validate-oci-index.sh"), "--archive", str(archive_path)],
                check=True,
                capture_output=True,
                text=True,
            )

        self.assertIn("PASS: OCI archive contains linux/amd64 and linux/arm64", result.stdout)
