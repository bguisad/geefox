# CloakBrowser 深度指纹支持、IPGEO 联动与专用扩展包设计规划

> 本文档为 GeeFox 对 CloakBrowser 开源指纹引擎与反检测能力的完整架构规格与分阶段落地计划（定稿版）。

## 1. 背景与 CloakBrowser 核心能力分析

CloakBrowser（开源免 Key 基线 `v146` / macOS `v145`）是基于 Chromium 源码进行 C++ 级补丁的隐身浏览器，与 `playwright-stealth` 等 JS 注入方案有本质差异：

1. **进程级 C++ 指纹参数体系（非 Context 级热切换）**
   - `--fingerprint=<10000..99999>`：主指纹种子，在 C++ 层统一派生自洽的 Canvas、WebGL、Audio、Fonts、GPU、硬件并发数、设备内存与屏幕规格。
   - `--fingerprint-platform=<windows|macos|linux>`：控制 `navigator.platform`、UA 操作系统特征与 GPU 候选池。
   - 可选硬件/噪声微调标志：`--fingerprint-gpu-vendor`（`NVIDIA` / `Intel`）、`--fingerprint-hardware-concurrency`、`--fingerprint-device-memory`、`--fingerprint-screen-width`、`--fingerprint-screen-height`、`--fingerprint-platform-version`、`--fingerprint-storage-quota`、`--fingerprint-taskbar-height`、`--fingerprint-noise=false`。
2. **Playwright 防泄露启动约定**
   - 必须通过 `ignore_default_args=["--enable-automation", "--enable-unsafe-swiftshader"]` 剥离 Playwright 默认注入，否则直接暴露 `navigator.webdriver = true` 与 SwiftShader 软件 WebGL 渲染器；
   - Windows 全模式与各平台有头模式需传入 `--ignore-gpu-blocklist`；
   - **禁止向 `new_context()` 传 `timezone_id` / `locale`**，必须改用 C++ 原生 `--fingerprint-timezone`、`--lang`、`--fingerprint-locale` 避免触发可被识别的 CDP Emulation；
   - 未指定固定视口时使用 `no_viewport=True`（有头配 `--start-maximized`），避免 Playwright 默认 `1280×720` 造成 `outerWidth/innerWidth` 穿帮。
3. **持久化种子与隔离随机种子**
   - 持久化目录通过 `.cloakbrowser-seed` 维持同一台设备的稳定指纹；临时隔离目录每次分配新随机种子以扮演全新访客/独立设备。
4. **IPGEO + WebRTC 自动对齐**
   - 根据代理或直连出口 IP 解析 `(exit_ip, country_code, timezone, locale)`，注入 `--fingerprint-timezone`、`--lang`、`--fingerprint-locale` 及 `--fingerprint-webrtc-ip=<exit_ip>`，消除跨地区 IP 与系统时区/语言/WebRTC IP 冲突。
5. **Humanize 拟人行为层（MIT 开源）**
   - 基于 Fitts 定律的贝塞尔鼠标轨迹、对数正态键盘敲击停顿与误打自纠正、按平台档位微步滚动，并避免 `page.wait_for_timeout()` 产生 CDP 行为信号。

---

## 2. GeeFox 现状根因诊断

1. **驱动层未针对 CloakBrowser 注入防泄露与指纹参数**：`DesktopChromiumProvider` 未区分 `kind == "cloakbrowser"`，启动时缺失 `ignore_default_args`、`--fingerprint`、`--fingerprint-platform` 与 `--ignore-gpu-blocklist`。
2. **单进程池化阻断随机指纹与流程中换指纹**：`DesktopBrowserPool` 仅以 `user_data_dir` 为键复用单进程，启动参数冲突直接报错；`recreate_context()` 只在同一进程新建 Context，无法刷新 CloakBrowser 进程级指纹与 WebRTC IP。
3. **默认走 Playwright CDP 模拟**：`flow.start` 与 `BrowserSession` 默认传 `viewport(1440×900)`、`zh-CN`、`Asia/Shanghai`，触发 CDP Emulation 且在海外代理下时区语言错位。
4. **IPGEO 与 WebRTC 保护残缺**：仅静态预测试代理配置在手动勾选 `syncTimezone` 时可写 CDP 时区，不支持自定义/动态隧道代理实时解析、无 Locale 联动、无 WebRTC IP 保护、无离线 MMDB 加速。
5. **缺少扩展包深度对抗与单任务多实例真并发**：现有 `control.loop` 并发只在同一浏览器 Context 开多标签页（共享指纹/IP/Cookie），无法满足高风控站点单任务内多独立指纹+多代理物理并发需求。

---

## 3. 最终定稿设计决策

1. **范围与开源策略（P0–P2 · 100% 纯开源免费）**：不接入任何 CloakBrowser License Key 或付费 Pro 通道，完全基于开源免 Key Chromium 内核与 MIT 算法构建；使用纯 Python 标准库实现 MaxMind DB v2 读取器，不引入额外外部编译依赖。
2. **IPGEO 解析策略（默认轻量在线 + 可选离线库加速）**：
   - 默认零磁盘开销，直接走轻量在线解析（L1 静态代理缓存 → L3 在线 `ipwho.is` / 备用接口）；
   - 在「设置 → 任务执行」与「运行环境 → CloakBrowser」提供 **「下载离线 GeoIP 库加速」** 按钮（原子下载并校验 `GeoLite2-City.mmdb`）；下载后自动切换至 **L2 出口 IP 探测 + 本地离线 MMDB 毫秒级解析**。
3. **CloakBrowser 专用扩展包（`builtin.cloakbrowser`）**：
   - **默认关闭**（`defaultEnabled: false`），在「节点管理器」开启前强制检查本机已安装开源 CloakBrowser 内核，未安装时呈现 `engine_missing` 状态并引导安装；
   - **非侵入式编排引导 + 运行期硬拦截**：用户在 Chrome/Edge 规则中拖入或保存 `cloak.*` 节点时，画布仅非强制性提示并引导手动切换，**绝不自动改写规则 `runtimeId`**；但在实际运行/试跑/调试/计划任务执行前于引擎层硬拦截（错误码 `CLOAK_ENGINE_REQUIRED`），拒绝非 CloakBrowser 引擎执行。
4. **轻量化命名指纹档案库（Profile Vault）**：内置于 `builtin.cloakbrowser`，存放在 `<data_dir>/cloak-profiles/<profileName>/`，支持在节点管理器抽屉中创建、按名复用、一键重置种子、删除；运行时对同一命名档案加异步锁避免双开冲突。
5. **单任务多指纹实例并发上限**：默认上限 **4**，支持用户在 `builtin.cloakbrowser` 扩展包配置中手动调高至 **16**（`> 4` 时界面给出内存占用提示）。

---

## 4. 五层总体架构

1. **L1 · 启动参数编译器（`geefox_actuator/browser/fingerprint.py`）**：统一 `FingerprintConfig` 模型、`ignore_default_args` 强制剥离、C++ 原生标志编译、从 `new_context` 剥离 CDP 模拟参数、`.cloakbrowser-seed` 读写与重置。
2. **L2 · 混合双源 IPGEO + WebRTC 引擎（`geefox_actuator/browser/geoip.py` + `mmdb.py`）**：三层降级（代理缓存 → 离线 MMDB → 在线接口）、110+ 国家→BCP47 语言映射、WebRTC 出口 IP 注入、`GeoIpDbManager` 后台下载/校验/删除管理（Windows 安全的句柄释放）。
3. **L3 · 双模式浏览器进程池与进程级重建（`DesktopBrowserPool` + `DesktopChromiumProvider` + `BrowserProvider`）**：持久设备模式（`.cloakbrowser-seed`）、隔离临时目录模式（`ephemeral-profiles`）、`recreate_browser()`、`spawn_isolated()`、启动期僵尸目录清扫。
4. **L4 · 基础流程配置 + `builtin.cloakbrowser` 专用扩展包**：
   - **基础配置**：运行环境默认指纹与 IPGEO 卡、增强版 `probe_browser_profile` 体检、`flow.start` 指纹与原生视口配置、`net.proxy` 换代理联动 IPGEO 与随机指纹重起。
   - **专用扩展包节点（分类 `cloak` · 「指纹对抗」）**：
     - `cloak.swarm_pool`（容器）：单任务多指纹实例真并发（`worker_pool` / `per_item` / `multi_identity`，1..16 并发，独立进程/独立指纹/独立代理/独立 IPGEO，按 Worker 分组 Trace，停止/异常 100% 回收子进程与临时目录）；
     - `cloak.profile_scope`（容器）：隔离指纹或命名档案作用域子图；
     - `cloak.identity_switch`（线性）：流程中换指纹种子、硬件画像、重探动态隧道代理 IPGEO+WebRTC；
     - `cloak.fingerprint_probe`（线性）：实时采集并断言 `seed / webdriver / WebGL / Timezone / Locale / WebRTC` 一致性；
     - `cloak.human_action`（线性）：高阶拟人浏览预热、精细打字/点击与无 CDP 静默等待。
5. **L5 · MIT 开源 Humanize 拟人引擎 & AI Agent 协同**：`geefox_actuator/browser/humanize.py` 赋能 `interact.*`（`off` / `default` / `careful`），并更新 `geefox-agent` 仅在扩展包启用后按需编排 `cloak.*` 节点。

---

## 5. 分阶段实施路线图与验收跟踪

### Phase 1（P0 · 纯开源隐身底座 + 混合 IPGEO + 双模式进程池 + 运行环境 UI）
- [x] **Step 0**：落盘本文档 `docs/design/cloakbrowser-fingerprint-and-extension-plan.md`
- [x] **Step 1**：实现零外部依赖纯 Python MaxMind DB v2 读取器 `geefox-actuator/src/geefox_actuator/browser/mmdb.py`
- [x] **Step 2**：实现混合在线优先 + 可选离线加速 IPGEO 引擎与管理器 `geefox-actuator/src/geefox_actuator/browser/geoip.py`
- [x] **Step 3**：实现指纹配置模型、`.cloakbrowser-seed` 与启动参数编译器 `geefox-actuator/src/geefox_actuator/browser/fingerprint.py`
- [x] **Step 4**：升级 `geefox-actuator/src/geefox_actuator/browser/provider.py` 与 `session.py`（支持 `kind` 感知、`recreate_browser`、`spawn_isolated` 与 CloakBrowser 原生视口）
- [x] **Step 5**：升级 `geefox-desktop/backend/runtime_providers.py`（双模式 `DesktopBrowserPool`、`acquire_isolated`、进程级重建与增强版 `probe_browser_profile`）
- [x] **Step 6**：升级 `geefox-desktop/backend/store.py` 与 `server.py`（`fingerprint_config_json` 迁移、种子重置与 GeoIP 离线库管理 API）
- [x] **Step 7**：新增 `GeoIpAcceleratorCard.tsx`，完善 `DesktopSettingsView.tsx`、`DesktopViews.tsx` 与双语 i18n
- [x] **Step 8**：补充单元/集成测试并完成全量后端 `pytest` 与 `geefox-desktop` 前端构建、i18n 验证

### Phase 2（P1 · 流程基础集成 + `builtin.cloakbrowser` 扩展包底座 + Profile Vault）
- [x] `flow.start` 与 `net.proxy` 协议及执行器升级（修复硬编码时区语言、支持代理换指纹进程重建）
- [x] 注册 `builtin.cloakbrowser` 扩展包（默认关闭、`requiredRuntimeKind="cloakbrowser"` 双闸门校验、`CLOAK_ENGINE_REQUIRED` 运行期硬拦截）
- [x] 实现轻量化 Profile Vault 后端（创建/复用/重置种子/删除 + 并发访问锁）与节点管理器抽屉管理面板
- [x] 实现 `cloak.identity_switch`、`cloak.fingerprint_probe` 与 `cloak.profile_scope`
- [x] 画布与编排器非侵入式切换引擎提示条（不自动修改 `runtimeId`）

### Phase 3（P1.5 · `cloak.swarm_pool` 单任务多指纹真并发）
- [x] 实现 `cloak.swarm_pool` 调度内核（`worker_pool` / `per_item` / `multi_identity`，1..16 并发上限、轮换与失败换身份重试、单槽位预览推流、`worker_traces` 树形分组）
- [x] `ActuatorRunner` 多 Worker 并发写入安全锁（`datasets`、`output.emit`、`StateStore`、人工介入弹窗串行化）
- [x] 前端画布容器卡片 `cloak.swarm_pool` / `cloak.profile_scope` 渲染与调试台并发分组 Trace 视图
- [x] 暂停/停止/取消与样本试跑并发限流测试（验证 0 僵尸进程、0 残余目录）

### Phase 4（P2 · 开源拟人化、Agent 协同与全量回归）
- [x] 实现 `geefox_actuator/browser/humanize.py`（Fitts 鼠标曲线、对数正态敲键、平台档位滚动）并接入 `interact.*`
- [x] 实现 `cloak.human_action`（含无 CDP 静默等待与浏览预热）
- [x] 更新 `geefox-agent` 节点指南与测试；完成 `geefox-orchestrator` & `geefox-desktop` 全量 `zh-CN` / `en-US` i18n 审计与回归构建
