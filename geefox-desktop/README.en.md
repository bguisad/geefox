<div align="center">
  <img src="./build/icon.png" width="88" height="88" alt="GeeFox Logo" />
  <h1>GeeFox Desktop User Guide</h1>
  <p><strong>Visual Crawler — AI-Powered Visual Browser Scraping &amp; Automation Client</strong></p>
  <p>
    <a href="./README.md">简体中文</a> |
    <a href="./README.en.md"><strong>English</strong></a> |
    <a href="../README.en.md">Repository Home</a> |
    <a href="https://github.com/gee-fox/geefox/releases">Releases</a> |
    <a href="../LICENSE">License</a>
  </p>
</div>

GeeFox Desktop is the cross-platform native desktop application for the Visual Crawler suite, combining a visual workflow canvas, GeeFox Agent AI copilot, multi-browser anti-detection execution, proxy network management, scheduled automation, and centralized data delivery.

<p align="center">
  <img src="../docs/images/01-studio-agent-light.png" alt="GeeFox Desktop Main Studio Interface" width="100%" />
</p>

---

## Key Capabilities

- **Prompt-to-Workflow AI Copilot**: Describe target pages and fields in natural language; GeeFox Agent inspects pages, builds graphs, runs live browser checks, verifies output schemas, and suggests ready-to-enable schedule presets.
- **Visual Studio &amp; Dark Execution Replay**: Design free-layout graphs with pagination loops, fallback locators, live execution highlights, and dual-theme (Light/Dark) historical task replay.
- **Zero-Setup Multi-Browser Support**: Supports system Chrome, Edge, Chromium, and anti-fingerprinting CloakBrowser out of the box, including CDP attachment to live authenticated sessions.
- **Managed Proxy Network**: Organize HTTP, HTTPS, and SOCKS5 proxies with egress IP / geo / latency checks and cross-page bulk testing, enabling, disabling, and deletion.
- **Resilient Scheduling**: Configure Cron, interval, date-window, and one-shot jobs with tray background operation and automatic catch-up prompts when runs are missed offline.
- **Data Center &amp; Sink Receipts**: Inspect rows in table mode or searchable JSON tree view, purge linked SQLite/Redis dedup cache keys alongside deletions, export CSV/JSON/JSONL, and replay failed Webhook/HTTP/Kafka/PostgreSQL/MySQL deliveries.
- **Reusable Compound Nodes (`.gfn`)**: Package frequent multi-node sequences into portable `.gfn` compound node archives.

---

## Interface Gallery

<table>
  <tr>
    <td width="50%" align="center">
      <strong>Workflows · Visual Cards &amp; Status Badges</strong><br /><br />
      <img src="../docs/images/03-workflows-overview.png" alt="Workflows Overview" width="100%" />
    </td>
    <td width="50%" align="center">
      <strong>Task Replay · Dark Theme &amp; Trace Inspector</strong><br /><br />
      <img src="../docs/images/02-studio-dark-debug.png" alt="Dark Mode Task Replay" width="100%" />
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <strong>Task Center · Live Progress &amp; Proxy Tags</strong><br /><br />
      <img src="../docs/images/04-task-center.png" alt="Task Center" width="100%" />
    </td>
    <td width="50%" align="center">
      <strong>Schedules · Cron &amp; Overlap Controls</strong><br /><br />
      <img src="../docs/images/05-schedules.png" alt="Schedules View" width="100%" />
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <strong>Data Center · Cache Linkage &amp; JSON Viewer</strong><br /><br />
      <img src="../docs/images/06-data-center-json.png" alt="Data Center JSON Viewer" width="100%" />
    </td>
    <td width="50%" align="center">
      <strong>Proxy Network · Metrics &amp; Bulk Operations</strong><br /><br />
      <img src="../docs/images/07-proxy-network.png" alt="Proxy Network" width="100%" />
    </td>
  </tr>
</table>

---

## Quick Start

Download the latest native installer for your platform from [GitHub Releases](https://github.com/gee-fox/geefox/releases) (no external Python environment setup required):

- **Windows (`x64` / `arm64`)**: `GeeFox-Desktop-*-Windows-x64.exe` / `GeeFox-Desktop-*-Windows-arm64.exe`
- **macOS (`AppleSilicon` / `Intel`)**: `GeeFox-Desktop-*-macOS-AppleSilicon-arm64.dmg` / `GeeFox-Desktop-*-macOS-Intel-x64.dmg` (if Gatekeeper warns after moving to `/Applications`, run once: `xattr -cr "/Applications/GeeFox Desktop.app"` or trust it in System Settings)
- **Linux (`x64` / `arm64`)**: `GeeFox-Desktop-*-Linux-x64.deb` / `.AppImage` and `GeeFox-Desktop-*-Linux-arm64.deb` / `.AppImage`

1. **Select Runtime**: Verify Chrome, Edge, or **CloakBrowser** in **Runtime Environments** until the header status pill reads green (**Normal**).
2. **Add Proxies (Optional)**: Import or add proxies in **Proxy Network** and verify latency; direct connection stays default unless overridden per node, task, schedule, or Agent fallback.
3. **Create &amp; Test Workflow**: Design manually on the canvas or prompt **GeeFox Agent**, then inspect traces and extracted samples via **Dry Run**.
4. **Automate &amp; Deliver**: Turn verified workflows into **Schedules** and review or deliver extracted datasets from **Data Center**.

See the [Repository Overview README](../README.en.md) for the complete end-user manual.

---

## License &amp; Contact

GeeFox Desktop is distributed under the **GeeFox Dual License v1.0** (Non-Commercial Source-Available License + Commercial License). Personal learning and non-profit evaluation are permitted. Individuals and company employees can use the unmodified official direct installers for everyday personal or internal workplace use with no per-seat fee for standard features. Other commercial uses require a written agreement. See [LICENSE](../LICENSE) for details.

Website: [https://geefox.org](https://geefox.org) · Email: `feedback@geefox.org`  
Copyright (c) 2026 Yansong Zhu (朱岩松). All rights reserved.
