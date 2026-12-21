<div align="center">
  <img src="./geefox-desktop/build/icon.png" width="92" height="92" alt="GeeFox Logo" />
  <h1>GeeFox</h1>
  <p>
    <strong>Agent 时代的可视化爬虫工作台</strong><br />
    <span>用自然语言操控Agent编写、维护、管理你的爬虫工作流</span>
  </p>
  <p>
    <a href="https://github.com/gee-fox/geefox/releases"><img src="https://img.shields.io/github/v/release/gee-fox/geefox?style=flat-square&amp;color=2563EB&amp;label=Release" alt="Latest Release" /></a>
    <a href="https://github.com/gee-fox/geefox/stargazers"><img src="https://img.shields.io/github/stars/gee-fox/geefox?style=flat-square&amp;color=F59E0B&amp;label=Stars" alt="GitHub Stars" /></a>
    <img src="https://img.shields.io/badge/Platform-Windows%20%7C%20Linux%20%7C%20macOS-0F172A?style=flat-square" alt="Platforms" />
    <img src="https://img.shields.io/badge/Arch-x64%20%7C%20ARM64-334155?style=flat-square" alt="Architectures" />
    <a href="https://github.com/gee-fox/geefox-templates"><img src="https://img.shields.io/badge/Templates-Community-7C3AED?style=flat-square" alt="Template Community" /></a>
    <a href="./LICENSE.zh-CN.md"><img src="https://img.shields.io/badge/License-Non--Commercial%20%2B%20Commercial-059669?style=flat-square" alt="Dual License" /></a>
  </p>
  <p>
    <a href="#跟着动图试一次">快速开始</a> ·
    <a href="#核心亮点">核心亮点</a> ·
    <a href="#界面与功能全景">界面全景</a> ·
    <a href="#下载与安装">下载安装</a> ·
    <a href="https://geefox.org">官方网站</a> ·
    <a href="https://github.com/gee-fox/geefox-templates">模板社区</a>
  </p>
  <p>
    <strong>简体中文</strong> | <a href="./README.en.md">English</a>
  </p>
</div>

<p align="center">
  <img src="./docs/images/00-agent-to-data-demo.gif" alt="GeeFox 演示：在 Agent 输入采集需求 → 自动在画布编排 5 个节点 → 实时执行 → 产出结构化数据集" width="100%" />
</p>
<p align="center">
  <sub>自然语言提需求 → GeeFox Agent 自动侦察并编排节点 → 浏览器实时执行 → 结构化数据集直接落地</sub>
</p>

> **GeeFox 解决什么问题？**  
> 传统脚本爬虫门槛高、维护累；纯 CLI AI Agent 像黑盒一样难以调试和稳定复用。GeeFox 把 **AI 自动编排** 与 **可视化可手改流程** 合二为一，100% 本地运行：你可以让 Agent 一句话搭出工作流，也可以随时在画布里精调、回滚版本、直接用日常浏览器或反检测内核执行，并接通数据库、消息告警与模板社区。

---



## 跟着动图试一次

[安装 GeeFox Desktop](#下载与安装) 后，在「运行环境」里选一个可用的浏览器。使用 Agent 时，在「设置」的「OpenAI-Compatible 模型配置」中填写 API Base URL、模型名称和所需的 API Key。

在「流程管理」里点击「新建流程」，把下面这段话发给右侧的 **GeeFox Agent**。

```text
打开 https://books.toscrape.com/，采集图书目录的前两页。
每本书一行，提取完整书名（title）、价格（price）和详情页的完整链接（link）。
把结果写入数据集 books_catalog。
```

1. **看流程。** 在画布上检查 Agent 生成的节点。翻页上限应为 2 页，提取和写入都放在循环里，这样每一页的书都会保存下来。
2. **核对样本。** 点击「样本试跑」，打开「调试台 → 采集数据集」。检查长书名是否完整，详情链接能否直接打开。
3. **运行并导出。** 点击「运行」。任务完成后，在「数据中心」筛选 `books_catalog`，切换到「结构化表格」，勾选记录并选择「导出 → 导出 CSV」。

动图里的表格取自 GeeFox 实际导出的 CSV。第一页的第一本书是 *A Light in the Attic*，价格为 **£51.77**。两页各有 20 本书，共 40 个不同的详情链接。

想每天更新这张表？保存流程后，在「计划任务」里设置运行时间。如果只想收录新书，可以在写入前用 `link` 作为去重键。要保留每次的价格变化，则需要同时记录采集时间，避免仅按链接去重。


<img src="./docs/images/geefox-agent-books.gif" width="100%" alt="向 GeeFox Agent 提出图书采集需求，生成翻页、提取和写入节点，运行两页后在数据中心导出 40 条记录为 CSV" />
<p><sub>演示动画 · 从 Books to Scrape 的两页目录导出 40 条图书记录</sub></p>

---

## 核心亮点

- **自然语言一键生成可运行流程（GeeFox Agent）**：描述站点与目标字段后，自动完成侦察、节点拼装、真机试跑与质量验收，并可一键确认定时任务卡片。支持 OpenAI 兼容接口及 Ollama 等本地模型。
- **自由画布与 `.gfn` 复合节点**：内置导航交互、条件分支、分页循环容器、多策略容错定位、结构化提取及人工检查点；常用子流程可封装为 `.gfn` 复合节点跨机器复用与分享。
- **模板社区与可配置第三方社区源**：支持浏览、搜索、排序和一键导入官方模板，授权一次 GitHub 账号即可分享与更新；支持接入任意公开 GitHub / Fork 仓库，提供 **「提交 PR / 直接发布到主分支」** 双模式与无 Pages 自动降级。详见 [自建第三方模板社区指南](https://github.com/gee-fox/geefox-templates/blob/main/docs/self-host-community.md)。
- **浏览器扩展接管与自动页签分组**：通过 GeeFox Extension 直接驱动日常 Chrome / Edge 登录态，运行任务时自动以流程名创建 `tabGroups` 页签分组并轮换配色，弹窗自动继承所属分组。
- **多流程规模化管理与版本历史安全网**：流程管理支持分组、标签、健康状态筛选（零产出 / 上次异常）、网格 / 表格双视图与批量操作；编排画布「自动排版」上方内置「版本历史」，回滚前自动备份当前未保存画布，智能快照避免无效版本膨胀。
- **计划任务、漏触发补偿与失败告警**：支持单次定时、固定间隔、日期窗口及 Cron 表达式；关闭窗口最小化到托盘后后台常驻运行，错过触发可在重启后一键补跑；失败告警支持 **飞书、钉钉、企业微信、推推机器人、Webhook 与 SMTP 邮件**。
- **代理网络池与故障切换**：统一管理 HTTP / HTTPS / SOCKS5 节点，支持出口 IP、归属地与延迟测速、跨页批量操作及默认代理回退。
- **全链路数据中心与外部投递回执**：区分手动 / 计划任务 / Agent 发起的数据来源，支持树形 JSON 查看器、CSV / JSON / JSONL 导出、SQLite / Redis 去重缓存联动清理，以及 Webhook / HTTP API / Kafka / PostgreSQL / MySQL 投递与失败批量补推。

---

## 界面与功能全景

<table>
  <tr>
    <td width="50%" align="center">
      <strong>浅色模式 · Studio 画布与 AI 助手协驾</strong><br /><br />
      <img src="./docs/images/01-studio-agent-light.png" alt="GeeFox 浅色工作台与 AI 助手" width="100%" />
    </td>
    <td width="50%" align="center">
      <strong>深色模式 · 任务回放与调试台轨迹检查</strong><br /><br />
      <img src="./docs/images/02-studio-dark-debug.png" alt="GeeFox 深色模式与调试台" width="100%" />
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <strong>流程管理 · 缩略图总览与规模化管理</strong><br /><br />
      <img src="./docs/images/03-workflows-overview.png" alt="GeeFox 流程管理总览" width="100%" />
    </td>
    <td width="50%" align="center">
      <strong>任务中心 · 实时进度、耗时与代理标识</strong><br /><br />
      <img src="./docs/images/04-task-center.png" alt="GeeFox 任务中心" width="100%" />
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <strong>计划任务 · 定时规则、告警与触发统计</strong><br /><br />
      <img src="./docs/images/05-schedules.png" alt="GeeFox 计划任务管理" width="100%" />
    </td>
    <td width="50%" align="center">
      <strong>数据中心 · 详情抽屉、缓存联动与 JSON 查看器</strong><br /><br />
      <img src="./docs/images/06-data-center-json.png" alt="GeeFox 数据中心与 JSON 详情" width="100%" />
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <strong>代理网络 · 横向状态卡片、测速与批量管理</strong><br /><br />
      <img src="./docs/images/07-proxy-network.png" alt="GeeFox 代理网络管理" width="100%" />
    </td>
    <td width="50%" align="center">
      <strong>运行环境 · Chrome / Edge / CloakBrowser 配置与体检</strong><br /><br />
      <img src="./docs/images/08-runtime-environments.png" alt="GeeFox 浏览器运行环境" width="100%" />
    </td>
  </tr>
</table>

---
## 赞助鸣谢
![IPWO](./docs/images/IPWO.jpg)
[IPWO](https://www.ipwo.net/?ref=githubgeefox) 是一家专注于全球住宅代理 IP 服务的提供商，覆盖 195+ 个国家和地区。
提供动态住宅代理支持免费测试、静态住宅代理价格低至9.9元/月/条，及不限量住宅代理，支持 HTTP(S)、SOCKS5 协议、适用于网页数据采集、浏览器自动化、多地区网络访问及 SEO 监控等场景。优惠码：0204。


---

## 下载与安装

请前往 [GitHub Releases](https://github.com/gee-fox/geefox/releases) 下载对应系统的官方安装包（内嵌 Python 3.13 运行时，无需预装开发环境，支持应用内自动更新与 `SHA256SUMS.txt` 校验）：

| 操作系统 | 架构与安装包 | 安装说明 |
| :--- | :--- | :--- |
| **Windows** | `x64` / `ARM64` · `.exe` | 双击向导安装；若 SmartScreen 提示未知发布者，点击「更多信息 → 仍要运行」 |
| **macOS** | `Apple Silicon (arm64)` / `Intel (x64)` · `.dmg` | 拖入「应用程序」；因暂未公证，如提示无法打开，请执行一次 `xattr -cr "/Applications/GeeFox Desktop.app"` |
| **Linux** | `x64` / `ARM64` · `.deb` / `.AppImage` | `.deb` 使用 `sudo apt install ./安装包`；`.AppImage` 执行 `chmod +x` 后直接运行 |

<details>
<summary><strong>展开详细使用指南（运行环境 / 代理 / 编排 / 调度 / 数据 / 模板社区）</strong></summary>

### 1. 配置浏览器运行环境
首次启动后打开左侧 **运行环境**：软件会自动探测本机 Chrome、Edge 与 **CloakBrowser**。反爬较严格的站点推荐将 **本地 CloakBrowser 环境** 设为默认；若希望复用日常已登录状态，可在浏览器加载 **GeeFox 扩展**（扩展目录在 macOS / Linux AppImage 下自动同步到持久化用户目录）。

### 2. 准备代理网络（可选）
在 **代理网络** 中新建或批量导入 HTTP / HTTPS / SOCKS5 代理，支持测速并显示真实出口 IP、地理归属与延迟。直连仍为全局默认，代理仅在流程显式使用代理节点、任务/计划指定策略或 Agent 遇阻回退时启用。

### 3. 构建采集流程与版本历史
- **AI 生成**：在 **设置 → Agent 模型配置** 填写 OpenAI 兼容接口（支持 Ollama 本地模型），在右侧对话框用自然语言描述目标即可自动侦察并生成流程。
- **可视化编排**：支持拖拽交互、结构化提取、循环容器（Loop）与人工检查点（遇到登录/验证码时挂起等待人工处理后继续）。
- **版本历史与回滚**：在流程管理页或编排画布左侧「自动排版」上方点击 **版本历史**，可查看快照、导出 JSON 并一键回滚（回滚前自动备份当前未保存画布）。

### 4. 真机试跑与调试台排错
点击右上角 **样本试跑** 或 **运行**，画布会实时高亮当前节点并同步浏览器实况。展开底部 **调试台** 可查看逐节点耗时、入参/出参 JSON 与自动截图，完成后直接切换到 **采集数据集** 页签核对结果。

### 5. 任务中心、计划任务与失败通知
- **任务中心**：实时查看并行任务进度、暂停/恢复/中断，点击任意记录即可打开只读快照回放。
- **计划任务**：支持一次性、固定间隔、日期窗口与 Cron 表达式；在 **通知配置** 中添加飞书、钉钉、企业微信、推推机器人、Webhook 或 SMTP 邮件告警。最小化到系统托盘后可在后台持续调度，错过触发重启后提示补跑或跳过。

### 6. 数据中心与外部投递
在 **数据中心** 按发起来源（手动 / 计划任务 / Agent）筛选记录，支持摘要/表格/树形 JSON 查看、CSV / JSON / JSONL 导出、SQLite / Redis 去重缓存联动清理，以及 Webhook / HTTP API / Kafka / PostgreSQL / MySQL 投递与失败批量补推。

### 7. 模板社区与自定义节点（`.gfn`）
- **模板社区**：一键使用官方社区模板，或点击 **社区源** 添加任意公开 GitHub / Fork 仓库。授权一次 GitHub 账号即可跨源分享与更新，并在分享弹窗中切换「提交 PR」或「直接发布到主分支」。自建指南见 [self-host-community.md](https://github.com/gee-fox/geefox-templates/blob/main/docs/self-host-community.md)。
- **复合节点**：在画布框选节点或打开 **节点管理器**，将通用逻辑封装为 `.gfn` 复合节点导出分享。

</details>

---

想参与开发或提交 PR？请阅读 [贡献指南 (CONTRIBUTING.md)](./CONTRIBUTING.md)。

---

## 反馈

- **遇到问题或有功能建议？**  
  欢迎通过 [GitHub Issues](https://github.com/gee-fox/geefox/issues/new/choose) 反馈（可附带脱敏日志），或发送邮件至 `feedback@geefox.org`。

---

## 开源与商业许可

本项目采用 **双许可模式（Dual Licensing Model）**：

1. **非商业个人使用与源代码许可（GeeFox Non-Commercial Source-Available License v1.0）**  
   个人用户、学生及科研/非营利组织可按协议免费使用、学习与调试源码及安装包。第一部分仅授予非商业使用权限，二次分发须符合协议条款。
2. **商业授权许可（Commercial License）**  
   除下述官方直装包免费使用范围外，商业经营、内部商业生产、商业交付或盈利性数据服务须取得书面商业授权。

个人及企业员工可使用未经修改的官方直装包在桌面电脑上进行日常个人使用或内部办公，标准功能免按席位计费。软件包管理器索引和安装包分发规则见许可协议第十节。

完整协议文本请参阅：
- [英文正式条款 (LICENSE)](./LICENSE)
- [中文参考译本 (LICENSE.zh-CN.md)](./LICENSE.zh-CN.md)

商业授权与合作咨询：`feedback@geefox.org` · [https://geefox.org](https://geefox.org)  
Copyright (c) 2026 Yansong Zhu (朱岩松). All rights reserved.

## Star History

<a href="https://www.star-history.com/?repos=gee-fox%2Fgeefox&type=date&legend=top-left">
 <picture>
   <source media="(prefers-color-scheme: dark)" srcset="https://api.star-history.com/chart?repos=gee-fox/geefox&type=date&theme=dark&legend=top-left" />
   <source media="(prefers-color-scheme: light)" srcset="https://api.star-history.com/chart?repos=gee-fox/geefox&type=date&legend=top-left" />
   <img alt="Star History Chart" src="https://api.star-history.com/chart?repos=gee-fox/geefox&type=date&legend=top-left" />
 </picture>
</a>

## 推广致谢

- [Linux.do](https://linux.do/)
