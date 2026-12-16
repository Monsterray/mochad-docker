# mochad-docker Agent Instructions

The workspace `AGENTS.md` (one folder up, when this repository is checked out
inside the X10 workspace) defines safety, evidence, machine and Git
boundaries. This file adds packaging rules. It must not loosen the workspace
file.

This repository builds the Alpine image that runs a pinned mochad-redux
source. It owns the image, `mochad-entrypoint.sh`, the healthcheck, container
identity and groups, USB permission handling, OCI labels, Compose examples and
runtime hardening. It does not own daemon protocol behavior.

- Read first: `docs/configuration.md`, `docs/compatibility.md`,
  `docs/test-strategy.md`.
- Branches: `develop` is the default. Open PRs against `develop`.

## Invariants

- Keep packaging version, embedded Redux version, Redux SHA and Alpine base
  identity distinct.
- Keep documented build arguments, entrypoint behavior, ports, non-root runtime
  (`su-exec`), PUID/PGID/UMASK handling, USB supplementary group behavior, OCI
  labels and license paths.
- Builds consume the standalone Redux build/install contract, not workspace
  files or old source paths.
- Release builds pin Redux by SHA or tag, never a moving branch name.
- USB device access uses device mapping and the documented USB group. No
  privileged mode or broad capabilities. The cgroup rule needs `rw` only;
  `mknod` (`m`) is not needed (PR #18 removes it from the Compose files).
- Do not duplicate Redux unit/parser tests or bridge and Home Assistant
  behavior.

## Validation

`.validation/capabilities.json` selects the commands. Local source profile:

```sh
sh -n mochad-entrypoint.sh
python3 -m unittest discover -s tests
scripts/validate/version-consistency.sh
```

Image build, runtime identity, filesystem, USB group, labels, package inventory
and multiarchitecture checks need an isolated Docker runner. Without one they
are `NOT RUN` locally; GitHub Actions runs them on PRs. Build once per commit
and reuse the image.

## Prohibited

- Do not use production Docker, MQTT, Home Assistant, credentials, volumes or
  USB devices for validation.
- Do not change Redux source behavior from this repository.
- Do not claim QEMU or container startup as USB hardware validation.
