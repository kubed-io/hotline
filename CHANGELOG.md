# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

<!--
  These ARE the release notes. One SHORT line per entry, written for a user —
  never a paragraph. Say what someone can now do, not how it was built and not
  why. Internal work (CI, refactors, tests, docs) usually takes the
  `no changelog` label instead.

  ONLY EVER EDIT THE [Unreleased] SECTION. Every section below it is immutable.
  publish.yml (duplocloud/version-bump) rolls [Unreleased] into a dated version
  section at release time.
-->

## [Unreleased]

### Added

- `/started` and `/ready` probes, and the OpenAPI document at `/openapi.json` and `/openapi.yaml` (`--openapi false` turns it off).
- `hotline check` and `hotline schema` commands, and logging, store and telemetry flags (see `hotline --help`).

### Changed

- `/health` reports `name` in place of `service`, and each component's status under `components`, the store's engine and key prefix included.
- A plain `hotline` serves stdio, and `--transport http` binds 127.0.0.1 unless `--host` is given (it was http on 0.0.0.0); the image is unchanged.
- Per-request access log lines show only at `--log-level DEBUG`.
- hotline reads kubed-mcp's settings from the environment, `REDIS_*` included: beside a Kubernetes Service named `redis`, set `enableServiceLinks: false` or its injected `REDIS_PORT` stops the boot.

### Fixed

- A telemetry address (`TELEMETRY_PROFILES` or an OTLP endpoint) whose credentials end in `%40` instead of `@` is no longer shown in the log.

## [0.1.0] - 2026-12-02

### Added

- **Bootstrap `hotline` MCP server** with a `hello-world` tool, `/health` probe, CLI (`hotline`), and container image (`kubed/hotline`).
