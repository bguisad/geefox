<div align="center">

# GeeFox Desktop

**Visual Crawler — Visual Browser Scraping, Task Scheduling, and Agent Orchestration Workbench**

[简体中文](./README.md) | **English**

[![License: MIT](https://img.shields.io/badge/License-MIT-2563eb.svg)](#license-and-copyright)
![Platforms](https://img.shields.io/badge/Platform-Windows%20%7C%20Linux%20%7C%20macOS-475569.svg)
[![Website](https://img.shields.io/badge/Website-geefox.org-0f172a.svg)](https://geefox.org)

</div>

---

## Contents

- [Overview](#overview)
- [Key Features](#key-features)
- [Architecture and Repository Layout](#architecture-and-repository-layout)
- [Installation and Getting Started](#installation-and-getting-started)
- [Development and Packaging](#development-and-packaging)
- [Testing and Verification](#testing-and-verification)
- [Feedback and Support](#feedback-and-support)
- [License and Copyright](#license-and-copyright)

---

## Overview

**GeeFox Desktop** is a cross-platform Visual Crawler workbench built on **Electron** and **GeeFox Core** (`geefox-orchestrator`, `geefox-actuator`, `geefox-agent`, `protocol`).

It brings together node-based workflow authoring, AI Agent reconnaissance and orchestration, multi-browser runtime management, concurrent task execution, scheduled automation, persistent data storage and delivery, and proxy pool management inside a single desktop client.

---

## Key Features

### 1. Workflow Management and Visual Canvas
- **Visual Node Orchestration**: Author GFlow scraping pipelines on an Arco Design + FlowGram.AI canvas with auto-saved drafts, cloning, and JSON import/export.
- **Encapsulated Custom Nodes (`.gfn`)**: Package reusable subgraphs into custom node modules and install, upgrade, or remove node packages and cache backends (including built-in SQLite and Redis caches) via the Node Manager.
- **Sample Trial Runs and Checkpoints**: Run sample tests or production runs, inspect per-step inputs, outputs, and errors, and replay from recoverable failure checkpoints.

### 2. Agent Copilot
- **OpenAI-Compatible Models**: Connect any model provider supporting OpenAI-compatible chat and tool-calling APIs with streaming output, model discovery, and connection testing.
- **Per-Workflow Session Isolation**: Run and switch between multiple workflows concurrently without cross-talk or interrupting active Agent sessions across workflows.
- **Smart Probing and Automation Preferences**:
  - Automatically falls back to enabled proxies during target reconnaissance when direct access fails.
  - Configurable post-orchestration preferences under **Settings -> Agent**: **Auto Quality Test** (automatically runs and verifies output quality after authoring) and **Schedule Dispatch Prompt** (prompts to register completed workflows as recurring or one-time schedules).

### 3. Task Center
- **Concurrency and Lifecycle Control**: Configure maximum parallel workers and monitor queued, active, checkpoint-waiting, completed, failed, and stopped tasks.
- **Live Browser Preview and Human Checkpoints**: Stream live browser frames during execution and intervene interactively whenever a workflow hits a human verification checkpoint.
- **Read-Only History and Step Screenshots**: Optionally capture step-by-step screenshots and inspect historical task runs against read-only workflow snapshots.

### 4. Scheduled Tasks
- **Flexible Triggers**: Schedule one-time runs or recurring Cron jobs, inspect upcoming trigger times, and launch manual ad-hoc runs on demand.
- **Misfire Handling Policies**: Configure catch-up or skip behavior when scheduled windows are missed while the desktop app was closed, with missed-schedule alerts on startup.
- **Isolated Runtime and Proxy Binding**: Override workflow inputs, browser runtime profiles, and proxy settings per schedule.

### 5. Data Center
- **Filtered Inspection and Unified JSON Viewer**: Query emitted datasets by workflow, dataset name, date, keyword, or delivery status, and inspect payloads with a consistent light/dark tree JSON viewer.
- **Data-to-Cache Provenance and Cascade Deletion**: Track cache keys written or matched by each emitted record; deleting records keeps linked cache cleanup enabled by default to avoid stale deduplication entries.
- **Configurable Storage and Output Sinks**: Store application and dataset records in **SQLite**, **MySQL**, or **PostgreSQL** with guided storage migration, and deliver records to **Kafka**, **RabbitMQ**, **Redis Stream**, or **HTTP Webhook**.

### 6. Runtime Environments
- **Multi-Browser Backends**: Manage local Chrome / Edge (`local-cdp` or dedicated launch), Playwright Chromium, and the **CloakBrowser** anti-detection kernel.
- **Guided Onboarding**: Built-in runtime checks and management controls for selecting the active browser profile.

### 7. Proxy Network
- **Multi-Protocol Proxy Pool**: Configure `HTTP`, `HTTPS`, and `SOCKS5` proxies with quick URI/text import.
- **Egress and Geolocation Checks**: Probe IPv4/IPv6 exit addresses, country/region metadata, and timezone individually or in batches.
- **Batch Operations and Deep Integration**: Multi-select across pages to run **Batch Test**, **Batch Enable**, **Batch Disable**, or **Batch Delete**; assign a global default proxy, switch proxies inside a workflow (`net.proxy`), or bind proxies to tasks, schedules, and Agent probing.

### 8. Desktop Experience
- Supports **System / Light / Dark** appearance themes and **Left / Top** primary navigation layouts.
- Includes system tray minimization/quit behavior, launch-on-startup, GPU acceleration toggle, and data directory migration.

---

## Architecture and Repository Layout

`geefox-desktop` integrates the shared packages from the `geefox-core` workspace at build time and runtime:

| Directory | Responsibility |
| :--- | :--- |
| `geefox-desktop/` | Electron main/preload shell, Desktop React + Vite UI, FastAPI desktop backend, scheduler, SQLite/MySQL/PostgreSQL store, and cross-platform packaging scripts |
| `geefox-orchestrator/` | Shared workflow studio UI components, FlowGram canvas editor, live debug dock, and shared UI primitives |
| `geefox-actuator/` | Playwright execution kernel, browser/proxy session provider, `.gfn` custom node loader, and cache management |
| `geefox-agent/` | AI Agent backend service and tooling for site reconnaissance and workflow synthesis |
| `protocol/` | Shared `node-specs.json` schema and GFlow contract definitions |

---

## Installation and Getting Started

### Distribution Formats

| Target Platform | Formats | Python Runtime Notes |
| :--- | :--- | :--- |
| **Windows (x64)** | NSIS Installer (`.exe`), Portable Archive (`.zip`) | Bundles an isolated standalone Python `3.13` runtime and all core dependencies |
| **Linux (x64)** | `AppImage`, `.deb`, `.zip` | Bundles an isolated standalone Python `3.13` runtime and all core dependencies |
| **macOS (Apple Silicon `arm64` / `x64`)** | `.dmg`, `.zip` | Bundles an architecture-matched standalone Python `3.13` runtime and all core dependencies |

> Note:
> 1. Native installers (including each platform's embedded Python runtime) must be built on the corresponding host OS: Windows on Windows, Linux (`AppImage` / `.deb`) on Linux, and macOS (`.dmg` / `.zip`) on macOS for native packaging and code signing.
> 2. Packaged builds include all backend Python services and dependencies out of the box; browser binaries can use local Chrome/Edge or be installed inside **Runtime Environments**.

### First Launch

1. Download and install the GeeFox Desktop package for your platform and launch the application.
2. Open **Runtime Environments** to verify or configure an available browser backend (local Chrome/Edge, Playwright Chromium, or CloakBrowser).
3. To enable the AI Agent Copilot, open **Settings -> Agent**, configure an OpenAI-compatible Base URL, API Key, and model name, and save your settings.
4. Open **Workflows** to create or import a workflow, run a sample test, dispatch production tasks, or register a schedule.

---

## Development and Packaging

### Prerequisites

- **Python**: `>= 3.12`
- **uv**: Python package and workspace manager
- **Node.js**: `>= 22`
- **pnpm**: Frontend and desktop dependency manager

### 1. Install Dependencies

Run the following commands from the `geefox-core` workspace root (which contains `geefox-desktop/`):

```bash
# 1. Install Python workspace dependencies (Actuator, Agent, Desktop backend)
uv sync --locked --all-packages --all-extras

# 2. Install Playwright Chromium
uv run playwright install chromium

# 3. Install Node dependencies for Orchestrator and Desktop
pnpm --dir geefox-orchestrator install --frozen-lockfile
pnpm --dir geefox-desktop install --frozen-lockfile
```

### 2. Run Locally

Build web assets and start the Electron desktop client:

```bash
pnpm --dir geefox-desktop run build:web
pnpm --dir geefox-desktop start
```

To run the Vite development server directly (default port `5174`, proxying API requests to the desktop backend default port `8785`):

```bash
pnpm --dir geefox-desktop run dev:web
```

### 3. Build Installers

Run platform-specific distribution builds on the matching target OS (each automatically builds web assets and bundles the matching standalone Python `3.13` runtime):

```bash
# Windows x64 (outputs NSIS .exe and .zip)
pnpm --dir geefox-desktop run dist:win

# Linux x64 (run on Linux; outputs AppImage, .deb, and .zip)
pnpm --dir geefox-desktop run dist:linux

# macOS (run on macOS; outputs Apple Silicon arm64 and Intel x64 .dmg and .zip)
pnpm --dir geefox-desktop run dist:mac

# Or build Apple Silicon (arm64) / Intel (x64) individually on macOS
pnpm --dir geefox-desktop run dist:mac:arm64
pnpm --dir geefox-desktop run dist:mac:x64
```

Build outputs are written to `geefox-desktop/release/`. A ready-to-use multi-OS GitHub Actions workflow is also available at `.github/workflows/build-desktop.yml`.

---

## Testing and Verification

```bash
# Desktop backend test suite
uv run --no-sync --directory geefox-desktop pytest tests -q

# Core Actuator and Agent tests
uv run --no-sync pytest geefox-actuator/tests -q
uv run --no-sync pytest geefox-agent/tests -q

# Frontend typecheck and build check
pnpm --dir geefox-orchestrator run typecheck
pnpm --dir geefox-desktop run build:web
```

---

## Feedback and Support

- Website: [https://geefox.org](https://geefox.org)
- Email: `feedback@geefox.org`

---

## License and Copyright

Licensed under the [MIT License](https://opensource.org/licenses/MIT).

`Copyright © 2026 geefox.org`
