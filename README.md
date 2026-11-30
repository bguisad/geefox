<div align="center">

# GeeFox Desktop

**Visual Crawler — 可视化浏览器采集、任务调度与 Agent 编排桌面工作台**

**简体中文** | [English](./README.en.md)

[![License: MIT](https://img.shields.io/badge/License-MIT-2563eb.svg)](#开源协议与版权)
![Platforms](https://img.shields.io/badge/Platform-Windows%20%7C%20Linux%20%7C%20macOS-475569.svg)
[![Website](https://img.shields.io/badge/Website-geefox.org-0f172a.svg)](https://geefox.org)

</div>

---

## 目录

- [项目简介](#项目简介)
- [核心特性](#核心特性)
- [系统架构与仓库关系](#系统架构与仓库关系)
- [安装与使用](#安装与使用)
- [本地开发与打包](#本地开发与打包)
- [测试与质量检查](#测试与质量检查)
- [反馈与支持](#反馈与支持)
- [开源协议与版权](#开源协议与版权)

---

## 项目简介

**GeeFox Desktop** 是基于 **Electron** 与 **GeeFox Core**（`geefox-orchestrator`、`geefox-actuator`、`geefox-agent`、`protocol`）构建的桌面端可视化采集工作台（Visual Crawler）。

它将可视化流程画布、AI Agent 自动探测与编排、多浏览器内核管理、任务并发调度、定时计划任务、数据存储投递以及代理网络池整合在同一桌面客户端中，适合构建、调试与长期运行结构化网页采集流程。

---

## 核心特性

### 1. 流程管理与可视化画布
- **节点式可视编排**：基于 Arco Design 与 FlowGram.AI 画布编辑 GFlow 工作流，支持草稿自动保存、流程克隆及 JSON 导入/导出。
- **封装自定义节点（`.gfn`）**：支持选中画布子图封装为独立可复用节点包，并通过节点管理器安装、升级或卸载自定义节点包与缓存后端（如内置 SQLite / Redis 缓存）。
- **调试与检查点**：支持样本试跑与正式执行，可查看单步输入输出、错误诊断，并在可恢复的检查点上直接复验。

### 2. Agent 副驾（AI 辅助编排）
- **OpenAI-Compatible 模型接入**：可接入兼容 OpenAI Chat/Tool Calling 接口的各类大语言模型，支持流式响应、模型列表拉取与连通性测试。
- **多流程会话隔离**：每个流程拥有独立的 Agent 会话状态与并行执行能力，切换流程或同时新建流程互不干扰。
- **智能探测与自动化偏好**：
  - 探测目标站点网络不通时自动选用可用代理网络。
  - 可在「设置 -> Agent」中配置**质量测试**（编排完成后自动试跑并验证输出质量）与**任务下发**（编排完成后引导添加到计划任务）。

### 3. 任务中心
- **并发与状态管理**：支持配置最大并发数，实时查看任务状态（排队、运行中、等待人工确认、已完成、失败、已停止）。
- **实时预览与人工检查点**：执行期间实时展示浏览器页面画面；触发人工验证或登录检查点时，可在桌面端介入并恢复执行。
- **历史快照与步骤截图**：支持在任务执行设置中控制是否记录步骤截图，并可进入历史任务只读视图回看当时流程快照。

### 4. 计划任务
- **多样化触发方式**：支持一次性定时任务与标准 Cron 周期调度，可查看下次触发时间并按需手动立即触发。
- **错失补偿策略**：支持配置应用关闭或休眠错失调度窗后的补跑策略（跳过或补跑），启动后自动提示错失任务。
- **独立运行配置**：每个计划任务可独立指定输入参数、绑定运行环境与代理配置。

### 5. 数据中心
- **检索、分页与 JSON 查看**：支持按流程、数据集、时间、关键字与投递状态筛选记录，提供全应用统一的亮/暗双色树形 JSON 查看器。
- **数据与缓存关联联动**：记录每条采集数据写入或命中的去重缓存索引；删除数据时默认勾选并支持一并清理对应缓存，避免重复抓空。
- **多存储引擎与外部投递**：业务与数据存储支持 **SQLite**、**MySQL**、**PostgreSQL** 切换与数据迁移；输出目标支持投递至 **Kafka**、**RabbitMQ**、**Redis Stream** 与 **HTTP Webhook**，投递失败记录支持在任务/数据中心查看回执。

### 6. 运行环境
- **多种浏览器内核**：支持连接本机 Chrome / Edge（Local CDP 或独立启动）、Playwright Chromium 以及开源 **CloakBrowser** 反检测内核。
- **桌面端引导配置**：内置 OOBE 环境检测与管理视图，可在应用内配置与切换默认执行环境。

### 7. 代理网络
- **多协议代理池**：集中管理 `HTTP`、`HTTPS`、`SOCKS5` 代理配置，支持标准代理链接快速导入。
- **出口与归属地检测**：支持单个或批量检测代理可用性，校验 IPv4 / IPv6 出口地址及国家/地区/时区信息。
- **批量维护与多处联动**：支持跨页多选代理条目并执行**批量测试**、**批量启用**、**批量禁用**、**批量删除**；支持设为全局默认代理、在工作流内通过 `net.proxy` 动态切换，或在新建任务、计划任务、Agent 探测中单独指定。

### 8. 桌面端体验
- 支持**跟随系统 / 浅色 / 深色**主题，以及**左侧 / 顶部**主导航布局切换。
- 支持自定义窗口关闭行为（最小化到系统托盘或直接退出）、开机自启、硬件加速开关与自定义数据目录迁移。

---

## 系统架构与仓库关系

`geefox-desktop` 作为桌面端集成层，在构建和运行时协同引用 `geefox-core` 根目录下的核心子包：

| 模块目录 | 职责说明 |
| :--- | :--- |
| `geefox-desktop/` | Electron 主进程与预加载桥接、桌面端管理 UI（React + Vite）、FastAPI 本地桌面后端、调度器与多平台打包脚本 |
| `geefox-orchestrator/` | 共享前端编排工作台组件库、FlowGram 画布编辑器、调试台与通用 UI 组件 |
| `geefox-actuator/` | 基于 Playwright 的节点执行引擎、浏览器会话与代理控制、`.gfn` 节点包加载与缓存管理 |
| `geefox-agent/` | 面向爬虫编排与探测的 AI Agent 服务与工具集 |
| `protocol/` | 各服务共享的 `node-specs.json` 节点规范与 GFlow 工作流契约 |

---

## 安装与使用

### 安装包说明

| 目标平台 | 分发格式 | Python 运行时说明 |
| :--- | :--- | :--- |
| **Windows (x64)** | NSIS 安装包（`.exe`）、便携压缩包（`.zip`） | 已内置独立 Python `3.13` 运行时与全部核心依赖，安装后开箱即用 |
| **Linux (x64)** | `AppImage`、`.deb`、`.zip` | 已内置独立 Python `3.13` 运行时与全部核心依赖，安装/解压后开箱即用 |
| **macOS (Apple Silicon `arm64` / `x64`)** | `.dmg`、`.zip` | 已内置对应架构独立 Python `3.13` 运行时与全部核心依赖，安装后开箱即用 |

> 注意：
> 1. 跨平台原生安装包（包含对应架构独立 Python 运行时）需在匹配的系统下构建：Windows 包在 Windows 下构建，Linux 包在 Linux（如 `ubuntu-latest` / WSL2）下构建，macOS 包（`.dmg` / `.zip`）需在 macOS 下构建与签名。
> 2. 安装包内置了后端服务端与核心 Python 依赖；浏览器内核可通过「运行环境」使用本机 Chrome/Edge，或直接在应用内一键安装 Playwright Chromium / CloakBrowser。

### 首次启动指引

1. 下载并安装对应平台的 GeeFox Desktop 安装包，启动桌面应用。
2. 前往「运行环境」确认可用的浏览器内核（如系统 Chrome / Edge 或安装 Playwright Chromium / CloakBrowser）。
3. 如需使用 AI Agent 辅助编排，前往「设置 -> Agent」填写兼容 OpenAI 接口的 Base URL、API Key 与模型名称并保存。
4. 前往「流程管理」创建或导入采集流程，即可进行样本试跑、正式运行或添加为计划任务。

---

## 本地开发与打包

### 环境要求

- **Python**: `>= 3.12`
- **uv**: Python 包与工作区管理工具
- **Node.js**: `>= 22`
- **pnpm**: 前端依赖管理与构建工具

### 1. 安装依赖

以下所有命令默认在 `geefox-core` 工作区根目录执行（其中包含 `geefox-desktop/` 目录）：

```bash
# 1. 安装 Python 工作区依赖（Actuator / Agent / Desktop 后端）
uv sync --locked --all-packages --all-extras

# 2. 安装 Playwright Chromium 内核
uv run playwright install chromium

# 3. 安装前端与桌面端 Node 依赖
pnpm --dir geefox-orchestrator install --frozen-lockfile
pnpm --dir geefox-desktop install --frozen-lockfile
```

### 2. 开发运行

构建前端静态资源并直接启动 Electron 桌面端：

```bash
pnpm --dir geefox-desktop run build:web
pnpm --dir geefox-desktop start
```

如需独立调试 Vite 前端页面（默认端口 `5174`，通过代理连接本地桌面后端默认端口 `8785`）：

```bash
pnpm --dir geefox-desktop run dev:web
```

### 3. 编译安装包

请在对应目标操作系统下执行相应平台的打包脚本（均会自动构建前端资源与对应平台内置独立 Python `3.13` 运行时）：

```bash
# Windows x64（输出 NSIS .exe 与 .zip）
pnpm --dir geefox-desktop run dist:win

# Linux x64（需在 Linux 环境运行，输出 AppImage、.deb 与 .zip）
pnpm --dir geefox-desktop run dist:linux

# macOS（需在 macOS 环境运行，同时输出 Apple Silicon arm64 与 Intel x64 的 .dmg 与 .zip）
pnpm --dir geefox-desktop run dist:mac

# 或在 macOS 上按需单独构建 Apple Silicon (arm64) / Intel (x64)
pnpm --dir geefox-desktop run dist:mac:arm64
pnpm --dir geefox-desktop run dist:mac:x64
```

打包产物默认输出至 `geefox-desktop/release/` 目录；仓库根目录的 `.github/workflows/build-desktop.yml` 已内置 Windows / Linux / macOS 三平台矩阵自动化构建配置。

---

## 测试与质量检查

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

## 反馈与支持

- 官方网站：[https://geefox.org](https://geefox.org)
- 问题反馈：`feedback@geefox.org`

---

## 开源协议与版权

本项目基于 [MIT License](https://opensource.org/licenses/MIT) 开源许可发布。

`Copyright © 2026 geefox.org`
