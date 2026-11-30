<div align="center">

# GeeFox

**Visual Crawler — Visual Browser Scraping, AI Agent Orchestration, and Cross-Platform Desktop Workbench**

[简体中文](./README.md) | **English**

[![License](https://img.shields.io/badge/License-Dual%20License-1d4ed8.svg)](#license)
![Platforms](https://img.shields.io/badge/Platform-Windows%20%7C%20Linux%20%7C%20macOS%20(x64%20%2F%20arm64)-475569.svg)
[![Release](https://img.shields.io/badge/Release-v0.0.1-0f766e.svg)](https://github.com/gee-fox/geefox/releases)
[![Website](https://img.shields.io/badge/Website-geefox.org-0f172a.svg)](https://geefox.org)

</div>

---

## Contents

- [Overview](#overview)
- [Key Features](#key-features)
- [Supported Installers and Architectures](#supported-installers-and-architectures)
- [Repository Structure](#repository-structure)
- [Local Development](#local-development)
- [Installer Packaging and CI Releases](#installer-packaging-and-ci-releases)
- [Testing and Verification](#testing-and-verification)
- [Feedback and Commercial Support](#feedback-and-commercial-support)
- [License](#license)

---

## Overview

**GeeFox** (Visual Crawler) is an end-to-end visual browser scraping workbench combining a FlowGram-based workflow studio, Playwright execution kernel, AI Agent reconnaissance and authoring copilot, and a cross-platform Electron desktop application maintained by `geefox.org`.

This unified repository contains the full stack:
- Desktop workbench (`geefox-desktop/`): Electron shell, task scheduler, data center, runtime manager, and proxy pool backend;
- Visual studio UI (`geefox-orchestrator/`): Shared Arco Design and FlowGram.AI workflow canvas and live debugger;
- Execution and Agent services (`geefox-actuator/`, `geefox-agent/`, `protocol/`): Playwright runtime, custom node loader, and LLM agent tooling.

---

## Key Features

### 1. Visual Workflow Authoring
- **Node-Based Canvas**: Design GFlow scraping pipelines on FlowGram.AI with draft auto-save, cloning, and JSON import/export.
- **Encapsulated Custom Nodes (`.gfn`)**: Package reusable subgraphs into custom node modules and manage node packages and cache backends (SQLite / Redis) via the Node Manager.
- **Debugging and Checkpoints**: Execute sample runs or production tasks, inspect step-by-step inputs and outputs, and replay from recoverable checkpoints.

### 2. Agent Copilot
- **OpenAI-Compatible Models**: Connect any OpenAI-compatible chat and tool-calling endpoint with streaming output, model discovery, and connectivity checks.
- **Per-Workflow Session Isolation**: Author and switch across multiple workflows concurrently without sharing or interrupting unrelated Agent runs.
- **Smart Probing and Preferences**:
  - Automatically falls back to enabled proxies during site reconnaissance if direct access fails.
  - Configurable **Auto Quality Test** and **Schedule Dispatch Prompt** preferences under **Settings -> Agent**.

### 3. Task Center and Scheduled Automation
- **Concurrent Execution and Checkpoints**: Configure concurrency limits, monitor live browser frames, toggle step screenshots, inspect historical read-only workflow snapshots, and intervene at human checkpoints.
- **Cron and One-Time Schedules**: Schedule recurring or one-shot runs with misfire catch-up policies and per-schedule input, browser runtime, and proxy overrides.

### 4. Data Center
- **Query, Pagination, and Unified JSON Viewer**: Filter emitted records by workflow, dataset, date, keyword, or delivery status, and inspect payloads with a consistent light/dark tree JSON viewer.
- **Data-to-Cache Provenance**: Track deduplication cache keys linked to emitted records with default-checked cascade cache cleanup upon deletion.
- **Storage Engines and Output Sinks**: Switch between **SQLite**, **MySQL**, and **PostgreSQL** with guided data migration, and stream outputs to **Kafka**, **RabbitMQ**, **Redis Stream**, or **HTTP Webhook**.

### 5. Runtime Environments and Proxy Network
- **Browser Backends**: Manage local Chrome / Edge (`local-cdp` or dedicated launch), Playwright Chromium, and **CloakBrowser** anti-detection runtimes.
- **Proxy Pool**: Manage `HTTP`, `HTTPS`, and `SOCKS5` proxies with quick import, IPv4/IPv6 exit and geolocation checks, multi-select batch test/enable/disable/delete, global defaults, and in-workflow proxy switching (`net.proxy`).

---

## Supported Installers and Architectures

Official releases publish **out-of-the-box native installers only**. Every architecture package embeds a standalone Python `3.13` runtime and all core backend dependencies:

| Operating System | Architectures | Installer Formats |
| :--- | :--- | :--- |
| **Windows** | `x64`, `arm64` | NSIS Installer (`.exe`) |
| **Linux** | `x64`, `arm64` | `AppImage`, `.deb` |
| **macOS** | `arm64` (Apple Silicon), `x64` (Intel) | `.dmg` |

> Note: Packaged installers embed all Python services and dependencies out of the box; browser binaries can use existing Chrome/Edge installations or be installed directly inside **Runtime Environments**.

---

## Repository Structure

| Path | Description |
| :--- | :--- |
| `geefox-desktop/` | Electron client, local FastAPI desktop backend, scheduler, data center, proxy manager, and packaging scripts |
| `geefox-orchestrator/` | Shared visual workflow editor UI (React + Arco Design + FlowGram.AI) |
| `geefox-actuator/` | Playwright workflow engine, session/proxy management, `.gfn` custom nodes, and output sinks |
| `geefox-agent/` | AI site reconnaissance and workflow authoring agent service |
| `protocol/` | Shared `node-specs.json` specifications and GFlow contracts |
| `.github/workflows/` | GitHub Actions 6-target installer build and Release automation |
| `LICENSE` / `LICENSE.zh-CN.md` | GeeFox Dual License texts (English and Simplified Chinese) |

---

## Local Development

### Prerequisites

- **Python**: `>= 3.12`
- **uv**: Python package and workspace manager
- **Node.js**: `>= 22`
- **pnpm**: Package manager (`10.x`)

### 1. Install Dependencies

```bash
uv sync --locked --all-packages --all-extras
uv run playwright install chromium
pnpm --dir geefox-orchestrator install --frozen-lockfile
pnpm --dir geefox-desktop install --frozen-lockfile
```

### 2. Run the Desktop Client Locally

```bash
pnpm --dir geefox-desktop run build:web
pnpm --dir geefox-desktop start
```

Or run the standalone Core services and web studio (default ports `8765` / `8766` / `5173`):

```bash
uv run geefox-actuator serve
uv run geefox-agent
pnpm --dir geefox-orchestrator dev
```

---

## Installer Packaging and CI Releases

Run platform build scripts on the matching host OS (outputs are written to `geefox-desktop/release/`):

```bash
# Windows (x64 and arm64 NSIS installers)
pnpm --dir geefox-desktop run dist:win
# Single-arch targets: dist:win:x64 / dist:win:arm64

# Linux (x64 and arm64 AppImage + .deb installers; run on Linux)
pnpm --dir geefox-desktop run dist:linux
# Single-arch targets: dist:linux:x64 / dist:linux:arm64

# macOS (Apple Silicon arm64 and Intel x64 .dmg installers; run on macOS)
pnpm --dir geefox-desktop run dist:mac
# Single-arch targets: dist:mac:arm64 / dist:mac:x64
```

The repository includes [build-desktop.yml](.github/workflows/build-desktop.yml), which builds all 6 platform/architecture installers in parallel on `workflow_dispatch` or `v*` tag pushes and automatically creates/updates the GitHub Release for tagged builds.

---

## Testing and Verification

```bash
uv run --no-sync --directory geefox-desktop pytest tests -q
uv run --no-sync pytest geefox-actuator/tests -q
uv run --no-sync pytest geefox-agent/tests -q
pnpm --dir geefox-orchestrator run typecheck
pnpm --dir geefox-desktop run build:web
```

---

## Feedback and Commercial Support

- Website: [https://geefox.org](https://geefox.org)
- Email and Commercial Licensing: `feedback@geefox.org`
- Issue Tracker: [GitHub Issues](https://github.com/gee-fox/geefox/issues)

---

## License

This software is governed by the **GeeFox Dual License (Non-Commercial Source License + Commercial License)**, not MIT or another permissive open-source license:

- **Non-Commercial Use**: Personal learning, academic research, non-profit projects, and limited private evaluation may view, compile, modify, and non-commercially redistribute the software free of charge under Part I of the license, subject to keeping all copyright and license notices intact.
- **Commercial Use**: Any production deployment by for-profit organizations, commercial data operations, SaaS/API/hosted scraping services, OEM bundling, or proprietary commercial redistribution requires a separate written **Commercial License** from `geefox.org` (`feedback@geefox.org`).

See [LICENSE](./LICENSE) (English) and [LICENSE.zh-CN.md](./LICENSE.zh-CN.md) (Simplified Chinese) for full terms.

`Copyright (c) 2026 geefox.org`
