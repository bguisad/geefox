<div align="center">
  <img src="./build/icon.png" width="88" height="88" alt="GeeFox Logo" />
  <h1>GeeFox Desktop 用户手册</h1>
  <p><strong>Visual Crawler — 可视化智能浏览器采集与自动化桌面客户端</strong></p>
  <p>
    <a href="./README.md"><strong>简体中文</strong></a> |
    <a href="./README.en.md">English</a> |
    <a href="../README.md">仓库主页</a> |
    <a href="https://github.com/gee-fox/geefox/releases">下载安装包</a> |
    <a href="../LICENSE.zh-CN.md">许可协议</a>
  </p>
</div>

GeeFox Desktop 是 Visual Crawler 系列的跨平台原生桌面客户端，整合了可视化流程画布、GeeFox Agent AI 助手、多内核浏览器与指纹反检测引擎、代理网络池、计划任务调度中心以及全链路数据管理中心。

<p align="center">
  <img src="../docs/images/01-studio-agent-light.png" alt="GeeFox Desktop 工作台主界面" width="100%" />
</p>

---

## 核心功能亮点

- **对话式 AI 流程构建（GeeFox Agent）**：用自然语言说明采集目标，自动分析页面结构、编排采集与代理节点、完成真机试跑验收并推荐计划任务。
- **可视化流程编辑与深色调试回放**：支持自由连线、分页循环容器、多策略 CSS/XPath 容错提取与双主题（浅色/深色）步骤回放。
- **内置多浏览器与反检测环境**：开箱支持本机 Chrome、Edge 与反指纹 CloakBrowser，支持持久化登录态与 CDP 会话接管。
- **代理池与跨页批量治理**：集中管理 HTTP / HTTPS / SOCKS5 节点，支持出口 IP 与地理归属测速、跨页勾选批量测试/启停/删除。
- **定时调度与错漏补跑机制**：覆盖 Cron、固定间隔、时间窗口与单次定时，支持最小化至系统托盘运行与休眠重启后的漏触发确认。
- **数据中心与多端投递回执**：统一查看结构化字段与原始 JSON 树形视图，支持去重缓存联动删除、多格式导出与 Webhook / HTTP / Kafka / PostgreSQL / MySQL 失败补推。
- **`.gfn` 自定义复合节点**：将高频复用流程封装为独立节点包跨工作区分享复用。

---

## 主要界面一览

<table>
  <tr>
    <td width="50%" align="center">
      <strong>流程管理 · 一目了然的规则卡片</strong><br /><br />
      <img src="../docs/images/03-workflows-overview.png" alt="流程管理" width="100%" />
    </td>
    <td width="50%" align="center">
      <strong>任务回放 · 深色模式与步骤调试台</strong><br /><br />
      <img src="../docs/images/02-studio-dark-debug.png" alt="深色模式任务回放" width="100%" />
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <strong>任务中心 · 实时进度与代理标识</strong><br /><br />
      <img src="../docs/images/04-task-center.png" alt="任务中心" width="100%" />
    </td>
    <td width="50%" align="center">
      <strong>计划任务 · 定时规则与防重入策略</strong><br /><br />
      <img src="../docs/images/05-schedules.png" alt="计划任务" width="100%" />
    </td>
  </tr>
  <tr>
    <td width="50%" align="center">
      <strong>数据中心 · JSON 查看与缓存联动</strong><br /><br />
      <img src="../docs/images/06-data-center-json.png" alt="数据中心与 JSON 详情" width="100%" />
    </td>
    <td width="50%" align="center">
      <strong>代理网络 · 横向指标与批量操作</strong><br /><br />
      <img src="../docs/images/07-proxy-network.png" alt="代理网络管理" width="100%" />
    </td>
  </tr>
</table>

---

## 获取安装包与快速上手

请前往 [GitHub Releases](https://github.com/gee-fox/geefox/releases) 获取最新对应平台安装包（内置运行环境，无需独立配置 Python）：

- **Windows (`x64` / `arm64`)**：`GeeFox-Desktop-*-Windows-x64.exe` / `GeeFox-Desktop-*-Windows-arm64.exe`
- **macOS (苹果芯片 `AppleSilicon` / Intel `x64`)**：`GeeFox-Desktop-*-macOS-AppleSilicon-arm64.dmg` / `GeeFox-Desktop-*-macOS-Intel-x64.dmg`（首次拖入「应用程序」后若提示签名校验，可在终端执行一次 `xattr -cr "/Applications/GeeFox Desktop.app"` 或在系统设置中手动信任）
- **Linux (`x64` / `arm64`)**：`GeeFox-Desktop-*-Linux-x64.deb` / `.AppImage` 与 `GeeFox-Desktop-*-Linux-arm64.deb` / `.AppImage`

### 上手四步流程

1. **检查运行环境**：进入 **运行环境** 页签选择 Chrome、Edge 或 **CloakBrowser**（高风控站点推荐），确认系统状态栏为绿色 **正常**。
2. **配置代理（按需）**：在 **代理网络** 导入或新建代理并完成连通测速；所有任务默认保持直连，仅在显式配置或风控回退时使用代理。
3. **编排与试跑流程**：点击 **新建流程** 手动连线，或在右侧 **GeeFox Agent** 输入需求直接生成流程并通过 **样本试跑** 核验数据。
4. **定时执行与数据消费**：在 **计划任务** 设置自动执行周期，于 **数据中心** 查看、导出结构化数据或推送至外部 Webhook / 消息队列 / 数据库。

更完整的逐模块操作细节请参阅 [项目主 README](../README.md)。

---

## 版权与许可

GeeFox Desktop 采用 **非商业源码可用 + 商业授权（Dual License v1.0）**。个人学习、科研及非营利场景可按协议免费使用。个人和企业员工使用未经修改的官方直装包进行日常个人使用或内部办公时，标准功能免按席位计费。其他商业使用须取得书面商业授权。详情见 [LICENSE](../LICENSE) 与 [LICENSE.zh-CN.md](../LICENSE.zh-CN.md)。

官方站点：[https://geefox.org](https://geefox.org) · 联系与支持：`feedback@geefox.org`  
Copyright (c) 2026 Yansong Zhu (朱岩松). All rights reserved.
