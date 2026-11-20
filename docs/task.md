# `geefox-core` 构建任务清单 (Task Tracker)

- [ ] **Phase 1：仓库初始化与 `protocol` 核心契约层 (`d:/osi/geefox-core`)**
  - [ ] 创建 `d:/osi/geefox-core` 工程目录结构与根级说明文档
  - [ ] 编写 `protocol/gflow.v1.schema.json`（GFlow IR v1 编排图 JSON Schema，含 `ValueOrRef`、`SmartLocator`、嵌套容器作用域）
  - [ ] 编写 `protocol/node-specs.json`（6 大类 21 个正交节点的参数契约与输出 Schema 规则，前后端共享 SSOT）
  - [ ] 编写 `protocol/stream-events.schema.json`（Actuator 调试事件流与 Agent `GraphPatch` 流式协议）

- [ ] **Phase 2：`geefox-actuator` Playwright 核心执行引擎**
  - [ ] 初始化 Python 工程 (`pyproject.toml`) 与核心模型层 (`models/ir.py`, `models/events.py`)
  - [ ] 实现可插拔浏览器底座 `BrowserProvider`（官方 Async Playwright 默认驱动 + `CDPBrowserProvider` 外部/指纹浏览器挂载扩展接口）
  - [ ] 实现安全表达式与变量解析引擎 (`resolver.py`：修复多模板贪婪 Bug，基于 JMESPath + AST 安全求值器取代 `eval()`)
  - [ ] 实现分层词法作用域与协程安全状态槽 (`scope.py`：`$input` / `$state` / `$loop` 隔离与线程安全累加)
  - [ ] 实现 `SmartLocator` 定位引擎与 `PageSessionManager`（Page 栈、Frame 解耦、`NetworkTap` 环形缓冲、本地 `ArtifactStore`）
  - [ ] 完整实现 6 大类 21 个高自由度 Playwright 节点执行器与 `ExecutionKernel`（含嵌套容器 Loop / TabScope / TryCatch）
  - [ ] 实现交互式真机勘探与调试能力（持久浏览器 Session、单步执行、实时 DOM 蒸馏分析器 `DOMDistiller`、选择器实时高亮与命中测试）
  - [ ] 实现 FastAPI + WebSocket/SSE 服务端与 CLI 命令行入口 (`geefox-actuator`)
  - [ ] 编写本地动态网页靶场与全节点自动化集成测试并跑通验证

- [ ] **Phase 3：`geefox-agent` 智能体（驱动 `geefox-actuator` 真实浏览器勘探与规则生成）**
  - [ ] 初始化 `geefox-agent` Python 工程与动态 OpenAI-Compatible 模型配置层（支持环境变量 + 前端面板动态传参）
  - [ ] 实现基于 `geefox-actuator` 的真机浏览器勘探工具集（调起 Actuator 真实渲染抓取、执行 `DOMDistiller` 理解 DOM 重复列表/详情/翻页结构、嗅探 XHR JSON 接口、真机实测候选 `SmartLocator`、调用 Actuator 执行规则子图试跑验证）
  - [ ] 实现渐进式结构化 `GraphPatch` 编排器与 Schema 校验自愈循环（`add_node` / `update_node` / `remove_node` / `connect_edge` / `auto_layout`）
  - [ ] 实现 Agent FastAPI SSE 流式接口并与 `geefox-actuator` 无缝联动测试

- [ ] **Phase 4：`geefox-orchestrator` 全新可视化流程编排工作台 (React 19 + `@xyflow/react` v12)**
  - [ ] 初始化 Vite + React 19 + TypeScript + `@xyflow/react` + Zustand + TailwindCSS 前端工程
  - [ ] 实现 `ScopeAnalyzer` 实时 DAG 拓扑上游过滤与动态 Output Schema 穿透推导引擎
  - [ ] 实现高信息密度自定义节点卡片与可视化嵌套作用域容器节点（`control.loop`、`page.tab_scope`、`control.try_catch`）
  - [ ] 实现核心交互组件：光标级变量胶囊选择器（含属性树展开 + 试跑真实样本值预览）、`ValueOrRef` 三态参数编辑器、`SmartLocator` 可视化构建器（带一键真机测试高亮）
  - [ ] 实现底部/分屏实时调试台（连接 `geefox-actuator` WebSocket 查看实时浏览器截图流、点选画面元素生成选择器、单步试跑、全链路 Trace 快照回放）
  - [ ] 实现右侧 `geefox-agent` 智能副驾面板（含 OpenAI-Compatible 模型配置弹窗、勘探过程可视化展示、画布节点渐进式动画生长与自动排版）
  - [ ] 内置典型高价值爬虫模板（列表自动翻页提取、列表进详情多页签抓取、SPA 网络接口嗅探提取）

- [ ] **Phase 5：全栈编译、真实浏览器端到端联调与交付文档**
  - [ ] 运行 `geefox-actuator` + `geefox-agent` 单元测试与真实 Playwright 端到端测试
  - [ ] 运行 `geefox-orchestrator` TypeScript 类型检查与生产构建 (`vite build`)
  - [ ] 编写清晰的启动脚本与 `README.md` 架构使用指南

## 2026-11-18 接续记录

依据 `AgentCopilotPanel.tsx` 和当前代码接通编排台入口。画布、节点检查器、副驾与 Actuator 调试台可在同一工作台使用。Agent 通过 SSE 渐进更新画布，同一次生成可整体撤销。执行轨迹支持查看单节点输出和浏览器截图。

已验证 TypeScript、前端生产构建和 Python 集成测试。本地端到端使用模拟 OpenAI-Compatible 服务和真实 Chromium，覆盖模型配置、DOM 勘探、选择器命中、渐进式 GraphPatch、撤销重做、单步执行、完整流程执行和截图点选。启动命令见项目根目录的 `README.md`。
