<div align="center">

# GeeFox

**Visual Crawler — 可视化浏览器采集、AI Agent 编排与跨平台桌面工作台**

**简体中文** | [English](./README.en.md)

[![License](https://img.shields.io/badge/License-Dual%20License-1d4ed8.svg)](#开源与许可协议)
![Platforms](https://img.shields.io/badge/Platform-Windows%20%7C%20Linux%20%7C%20macOS%20(x64%20%2F%20arm64)-475569.svg)
[![Release](https://img.shields.io/badge/Release-v0.0.1-0f766e.svg)](https://github.com/gee-fox/geefox/releases)
[![Website](https://img.shields.io/badge/Website-geefox.org-0f172a.svg)](https://geefox.org)

</div>

---

## 目录

- [项目简介](#项目简介)
- [核心特性](#核心特性)
- [安装包与平台支持](#安装包与平台支持)
- [项目结构](#项目结构)
- [本地开发与调试](#本地开发与调试)
- [多平台安装包构建与 CI 发布](#多平台安装包构建与-ci-发布)
- [测试与验证](#测试与验证)
- [反馈与商业支持](#反馈与商业支持)
- [开源与许可协议](#开源与许可协议)

---

## 项目简介

**GeeFox**（Visual Crawler）是一套集可视化流程编排、Playwright 执行引擎、AI Agent 自动探测生成以及跨平台桌面客户端于一体的浏览器采集工作台，由 `geefox.org` 团队研发与维护。

本仓库统一包含 GeeFox 全栈源码：
- 桌面端工作台（`geefox-desktop/`）：面向终端用户的一体化 Electron 客户端与任务调度、数据中心、代理管理后台；
- 可视化编排前端（`geefox-orchestrator/`）：基于 Arco Design 与 FlowGram.AI 的工作流画布与调试台；
- 核心执行与 Agent 服务（`geefox-actuator/`、`geefox-agent/`、`protocol/`）：Playwright 节点执行内核、浏览器内核扩展及 AI 自动化编排引擎。

---

## 核心特性

### 1. 流程管理与可视化画布
- **节点式可视编排**：使用 FlowGram.AI 画布编排 GFlow 采集流程，支持草稿自动保存、流程克隆与 JSON 导入/导出。
- **封装自定义节点（`.gfn`）**：可将画布子图封装为独立可复用节点包，并通过节点管理器安装、升级或卸载自定义节点及缓存数据库后端（SQLite / Redis）。
- **调试与检查点**：支持样本试跑与正式执行，提供单步输入/输出对比、错误追踪与失败检查点单步复验。

### 2. Agent 副驾（AI 自动编排）
- **OpenAI-Compatible 模型接入**：接入任意兼容 OpenAI Chat/Tool Calling 接口的大模型，支持流式输出、模型列表拉取与连通性测试。
- **多流程并行会话隔离**：不同流程拥有独立会话上下文，并行编排与页面切换互不干扰。
- **智能探测与自动化偏好**：
  - 探测目标站点直连不可达时自动切换可用代理网络。
  - 支持在「设置 -> Agent」配置**质量测试**（编排完成后自动试跑验收）与**任务下发**（引导添加到计划任务）。

### 3. 任务中心与计划任务
- **并发队列与人工检查点**：支持自定义并发数、实时浏览器画面预览、步骤截图开关、历史任务只读快照回看以及人工确认断点介入。
- **定时调度**：支持一次性定时任务与标准 Cron 周期任务，支持错失窗口补跑策略，并可为单个计划任务独立绑定输入参数、运行环境与代理。

### 4. 数据中心
- **分页浏览与统一 JSON 查看器**：按流程、数据集、时间、关键字与投递状态筛选记录，全应用采用统一的亮/暗双色树形 JSON 查看器。
- **数据与缓存关联联动**：记录每条数据写入或命中的去重缓存索引；删除数据时默认勾选联动清理对应缓存。
- **多存储引擎与外部投递**：支持 **SQLite**、**MySQL**、**PostgreSQL** 切换与数据迁移；输出支持 **Kafka**、**RabbitMQ**、**Redis Stream** 与 **HTTP Webhook**。

### 5. 运行环境与代理网络
- **多浏览器内核**：支持连接本机 Chrome / Edge（Local CDP 或独立启动）、Playwright Chromium 及 **CloakBrowser** 反检测内核。
- **代理网络池**：管理 `HTTP`、`HTTPS`、`SOCKS5` 代理，支持快捷导入、IPv4/IPv6 出口与地理位置测试、跨页多选批量测试/启用/禁用/删除、全局默认代理与工作流内动态切换（`net.proxy`）。

---

## 安装包与平台支持

所有正式版本仅发布**开箱即用原生安装包**，每个架构包内均已集成独立 Python `3.13` 运行时与全部核心后端依赖：

| 操作系统 | 支持架构 | 发布安装包格式 |
| :--- | :--- | :--- |
| **Windows** | `x64`、`arm64` | NSIS 安装包（`.exe`） |
| **Linux** | `x64`、`arm64` | `AppImage`、`.deb` |
| **macOS** | `arm64`（Apple Silicon）、`x64`（Intel） | `.dmg` |

> 说明：打包后的客户端已内置后端服务与全部 Python 依赖；浏览器内核可通过桌面端「运行环境」直接使用本机 Chrome/Edge，或在应用内安装 Playwright Chromium / CloakBrowser。

---

## 项目结构

| 目录 / 文件 | 说明 |
| :--- | :--- |
| `geefox-desktop/` | Electron 桌面客户端、本地桌面 FastAPI 后台、定时调度器、数据中心、代理池与多平台安装包构建脚本 |
| `geefox-orchestrator/` | 可视化工作流编排前端（React + Arco Design + FlowGram.AI） |
| `geefox-actuator/` | 基于 Playwright 的采集流程执行引擎、调试会话、代理驱动、输出投递与缓存管理 |
| `geefox-agent/` | AI 站点探测与流程自动编排 Agent 服务 |
| `protocol/` | 各服务共享的 `node-specs.json` 节点规范与 GFlow 契约定义 |
| `.github/workflows/` | GitHub Actions 6 架构自动构建与 Release 发布流水线 |
| `LICENSE` / `LICENSE.zh-CN.md` | GeeFox 自定义双重许可协议文本（英文与中文） |

---

## 本地开发与调试

### 环境要求

- **Python**: `>= 3.12`
- **uv**: Python 依赖与工作区管理
- **Node.js**: `>= 22`
- **pnpm**: 前端依赖管理与构建（`10.x`）

### 1. 安装依赖

```bash
# 安装 Python 工作区依赖（Actuator / Agent / Desktop 后端）
uv sync --locked --all-packages --all-extras

# 安装 Playwright Chromium
uv run playwright install chromium

# 安装前端与桌面端 Node 依赖
pnpm --dir geefox-orchestrator install --frozen-lockfile
pnpm --dir geefox-desktop install --frozen-lockfile
```

### 2. 启动桌面端开发环境

```bash
pnpm --dir geefox-desktop run build:web
pnpm --dir geefox-desktop start
```

如需单独启动核心后端与 Web 工作台（默认端口 `8765` / `8766` / `5173`）：

```bash
uv run geefox-actuator serve
uv run geefox-agent
pnpm --dir geefox-orchestrator dev
```

---

## 多平台安装包构建与 CI 发布

本地构建安装包请在对应目标操作系统下执行，产物默认输出至 `geefox-desktop/release/`：

```bash
# Windows（x64 + arm64 NSIS 安装包）
pnpm --dir geefox-desktop run dist:win
# 或分别构建单架构：dist:win:x64 / dist:win:arm64

# Linux（x64 + arm64 AppImage 与 .deb 安装包，需在 Linux 运行）
pnpm --dir geefox-desktop run dist:linux
# 或分别构建单架构：dist:linux:x64 / dist:linux:arm64

# macOS（Apple Silicon arm64 + Intel x64 .dmg 安装包，需在 macOS 运行）
pnpm --dir geefox-desktop run dist:mac
# 或分别构建单架构：dist:mac:arm64 / dist:mac:x64
```

仓库内置了 [build-desktop.yml](.github/workflows/build-desktop.yml) 工作流：
- 推送 `v*` 标签（如 `git tag -a v0.0.1 -m "Release v0.0.1" && git push origin v0.0.1`）或在 GitHub Actions 手动触发后，将自动并行构建 6 个平台/架构的安装包；
- 触发标签构建时会自动创建对应的 GitHub Release 并上传全部安装包。

---

## 测试与验证

```bash
# 桌面端后端测试
uv run --no-sync --directory geefox-desktop pytest tests -q

# 核心执行器与 Agent 测试
uv run --no-sync pytest geefox-actuator/tests -q
uv run --no-sync pytest geefox-agent/tests -q

# 前端类型检查与构建校验
pnpm --dir geefox-orchestrator run typecheck
pnpm --dir geefox-desktop run build:web
```

---

## 反馈与商业支持

- 官方网站：[https://geefox.org](https://geefox.org)
- 联系与商业授权咨询：`feedback@geefox.org`
- 问题反馈：[GitHub Issues](https://github.com/gee-fox/geefox/issues)

---

## 开源与许可协议

本项目采用**自定义双重许可协议（非商业源码许可协议 + 商业授权协议）**，而非 MIT 或其他常见宽松开源协议：

- **非商业使用**：个人学习、学术研究、非营利公益项目及有限内部测试可依据协议免费查看、编译、修改与非商业分发源码，前提是完整保留版权声明与协议文本。
- **商业使用**：任何企业生产部署、商业数据运营、对外 SaaS/API/云采集服务、OEM 集成或闭源商业分发，均须事前联系 `geefox.org`（`feedback@geefox.org`）购买或签署书面**商业授权协议**。

完整条款请阅读根目录 [LICENSE](./LICENSE)（英文正本）与 [LICENSE.zh-CN.md](./LICENSE.zh-CN.md)（中文文本）。

`Copyright (c) 2026 geefox.org`
