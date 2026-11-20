# `geefox-core` 全新架构与核心设计方案 (Design Plan)

> [!IMPORTANT]
> 本方案在深度解构原 `geefox` 源码痛点的基础上，遵循 **“零历史包袱、零业务耦合、零代码照搬”** 原则，从第一性原理重新设计 **可视化流程编排 (`geefox-orchestrator`) + Playwright 爬虫执行器 (`geefox-actuator`) + 页面理解与规则生成智能体 (`geefox-agent`)** 三位一体的纯粹爬虫内核。

---

## 一、现状深度诊断：原 `geefox` 为什么臃肿、难用且脆弱？

通过对原仓库前端（[nodeTypes.ts](file:///d:/osi/geefox/web/src/views/spider/flowDesign/js/nodeTypes.ts)、[NodeConfigDrawer.vue](file:///d:/osi/geefox/web/src/views/spider/flowDesign/component/drawer/NodeConfigDrawer.vue)、[BaseNode.vue](file:///d:/osi/geefox/web/src/views/spider/flowDesign/component/nodes/BaseNode.vue)、[index.vue](file:///d:/osi/geefox/web/src/views/spider/flowDesign/index.vue)）与后端执行器（[flow_runner.py](file:///d:/osi/geefox/geefox_node/core/flow_runner.py)、[spider_tasks.py](file:///d:/osi/geefox/geefox_master/web_server/api/v1/spider_tasks/spider_tasks.py)）的逐行审计，核心病灶归纳为四大维度：

### 1. 严重的业务耦合与架构臃肿
- **基础设施强绑定**：执行器内部硬编码直连业务侧中间件——`kafka_data_output` 节点混杂了 170+ 行 IOC 威胁情报解析策略（`ioc_parse_type`、ES 关联字段 `associated_spider_rule_id`、BS4 兜底提取）并强依赖全局 Kafka Producer（[flow_runner.py](file:///d:/osi/geefox/geefox_node/core/flow_runner.py#L762-L933)）；`crawl_cache_query` 在流程引擎内直接拼装 Redis 连接（[flow_runner.py](file:///d:/osi/geefox/geefox_node/core/flow_runner.py#L935-L966)）；截图、PDF、文件下载节点强耦合 `s3_uploader` 与 `pyvips`，未配 S3 直接抛异常中断流程（[flow_runner.py](file:///d:/osi/geefox/geefox_node/core/flow_runner.py#L1039-L1043)）。
- **底座沉重**：前端深陷 `vue-pure-admin` 后台管理系统（混杂暗网、TG、微信、X 等业务视图），无法独立嵌入或轻量运行。

### 2. 上下游数据流转与变量选择体验极差
- **无拓扑作用域感知**：[NodeConfigDrawer.vue](file:///d:/osi/geefox/web/src/views/spider/flowDesign/component/drawer/NodeConfigDrawer.vue#L194-L226) 构建可选变量时直接遍历 `props.allNodes`（全画布所有节点），导致用户在第 2 步就能选到第 10 步尚未执行的下游节点或无关分支节点；而真正汇总数据的 `data_collect` 因 `hasOutput: false` 反而在变量选择器中**完全隐身**。
- **黑盒式 ID 与无 Schema 盲写**：节点引用暴露的是可读性极差的内部时间戳 ID（如 `${node_174123456_1}`），且没有任何输出结构（Output Schema）推导。即便上游返回结构化数组，下游也无法点选属性树（如 `items[].url`），只能靠手写 `${loop_item_node_xxx.0.url}` 盲猜。
- **粗暴的字符串拼接与类型缺失**：选择变量时直接 `existing + varValue` 尾随追加（不识别光标位置，也无法切换“字面量/引用”模式），且 `number` / `switch` / `select` 类型参数根本无法优雅绑定上游变量。
- **控制流与数据流混为一谈**：`hasOutput` 既决定 VueFlow 右侧连线 Handle 样式，又决定是否有返回值；多标签页靠给**所有** `browser_*` 节点头部强插一个 `targetPage` 文本框（[nodeTypes.ts](file:///d:/osi/geefox/web/src/views/spider/flowDesign/js/nodeTypes.ts#L1489-L1496)），每个节点都要重复手填 `${page_id}`。

### 3. 大量节点实现损坏、前后端契约脱节与竞态 Bug
| 问题节点 / 机制 | 源码位置 | 真实缺陷剖析 |
| :--- | :--- | :--- |
| **`control_try_catch` 完全失效** | [flow_runner.py](file:///d:/osi/geefox/geefox_node/core/flow_runner.py#L336-L341), [L426-L435](file:///d:/osi/geefox/geefox_node/core/flow_runner.py#L426-L435) | Try 分支内子节点报错时，引擎去查**报错子节点自身**是否有 `catch` 连线（实际 `catch` 连在父级 `try_catch` 节点上），导致永远走不到 Catch 分支而直接崩溃。 |
| **`browser_handle_dialog` 必空转** | [flow_runner.py](file:///d:/osi/geefox/geefox_node/core/flow_runner.py#L1760-L1775) | 挂载 `page.on('dialog')` 后原地 `sleep(0.1)` 立即移除监听器；而弹窗是在**后续点击节点**才触发，100% 捕获不到任何弹窗。 |
| **弹窗与切页 (`wait_popup` / `switch_tab`) 失效** | [flow_runner.py](file:///d:/osi/geefox/geefox_node/core/flow_runner.py#L1748-L1758) | 先点击再进 `wait_for_event('popup')` 存在严重时序竞态；且只改 `self.page` 未改 `self._pages['default']`，下游 `_exec` 依然操作旧页签。 |
| **`browser_switch_frame` 引发崩溃** | [flow_runner.py](file:///d:/osi/geefox/geefox_node/core/flow_runner.py#L1693-L1710) | 将 `FrameLocator` 直接覆盖存入 `self._pages` 字典顶替 `Page` 对象，后续调用 `goto` / `evaluate` / `content` / `screenshot` 直接抛 `AttributeError`。 |
| **`wait_response` / `get_response` 竞态与缺参** | [flow_runner.py](file:///d:/osi/geefox/geefox_node/core/flow_runner.py#L1317-L1329) | 串行节点无法包裹触发请求的前置点击动作，XHR 往往在进入等待节点前已结束；且前端漏配 `returnType` 字段。 |
| **`browser_extract` 名不副实** | [flow_runner.py](file:///d:/osi/geefox/geefox_node/core/flow_runner.py#L1370-L1391) | 文档宣称支持多字段 KV 结构化提取，实则只能提取单一属性/文本（与 `get_text` 重复），逼迫用户连抓普通新闻列表都得手写 `browser_exec_playwright` Python 代码。 |
| **表达式前后端语言精神分裂** | [nodeTypes.ts](file:///d:/osi/geefox/web/src/views/spider/flowDesign/js/nodeTypes.ts#L192), [L1157](file:///d:/osi/geefox/web/src/views/spider/flowDesign/js/nodeTypes.ts#L1157) | 前端提示写 JS（`${list}.length`、`.includes()`），后端用 Python `eval(..., {"__builtins__": {}})` 执行；且 `control_condition` 报错进入 `except` 后执行 `bool(expr_str)`，任何非空报错表达式全被判为 `True`！ |
| **`browser_exec_js` 传参必崩** | [flow_runner.py](file:///d:/osi/geefox/geefox_node/core/flow_runner.py#L1457-L1462) | 前端提示用 `__args__` 接收参数，后端却硬包裹成无参箭头函数 `() => { ... }`。 |
| **循环体内变量修改丢失** | [flow_runner.py](file:///d:/osi/geefox/geefox_node/core/flow_runner.py#L550-L578) | 每次迭代 `copy()` 局部环境并在 `finally` 中 `reset(token)` 且不回写，循环内通过 `variable` 更新的状态在下一轮全部归零。 |
| **多变量模板贪婪匹配 Bug** | [flow_runner.py](file:///d:/osi/geefox/geefox_node/core/flow_runner.py#L83-L90) | `re.fullmatch(r'\$\{(.+?)\}', "${a}/${b}")` 首尾误匹配为单个 key `"a}/${b"`，查找失败后直接原样返回未解析字符串。 |

### 4. 旧版 AI 助手缺乏闭环能力
- 旧版通过正则抠取 Markdown 中的 `json-flow-node` 代码块（[index.vue](file:///d:/osi/geefox/web/src/views/spider/flowDesign/index.vue#L552-L648)），AI 定义的 `aiId: "node_1"` 与画布实际生成的 `node_174123_99` 脱节，导致 AI 生成的所有 `${node_1}` 变量引用在运行时全部失效；且无法修改/自愈已有节点，也无法调用执行器对生成的规则做真机试跑验证。

---

## 二、`geefox-core` 总体架构设计

### 1. 仓库形态与模块边界

新建独立纯净的 Monorepo 项目 `geefox-core`，以**统一编排中间表示协议 (`GFlow IR v1`)** 为唯一契约，彻底解耦三大核心子工程：

```text
geefox-core/
├── protocol/                     # 单一事实源 (SSOT)：JSON Schema 契约层
│   ├── gflow.v1.schema.json      # 流程编排图 IR 标准协议 (Nodes, Scopes, Edges, Schemas)
│   ├── node-specs.json           # 跨前后端共享的节点注册表定义 (参数契约 + 输出类型推导规则)
│   └── stream-events.schema.json # 执行器调试轨迹 & Agent 图补丁流式协议
├── geefox-orchestrator/          # [前端] 现代可视化爬虫编排与实时调试工作台
├── geefox-actuator/              # [执行层] 纯净 Playwright 高自由度执行引擎 (SDK + CLI + Debug Server)
└── geefox-agent/                 # [智能体] 页面自动勘探、结构理解与渐进式规则生成引擎
```

```mermaid
flowchart TB
    subgraph Core["geefox-core 生态闭环"]
        Proto["protocol (GFlow IR v1 & Node Specs)"]
        Orch["geefox-orchestrator (可视化流程编排工作台)"]
        Act["geefox-actuator (Playwright 核心执行引擎)"]
        Agent["geefox-agent (页面勘探与规则生成智能体)"]
    end

    Proto -.->|"Schema 驱动渲染与静态校验"| Orch
    Proto -.->|"Pydantic 严格编译与执行"| Act
    Proto -.->|"结构化 Graph Patch 约束"| Agent

    Orch -->|"1. 下发 GFlow IR / 单步执行 / 断点调试"| Act
    Act -->|"2. WebSocket 实时回传执行轨迹、变量快照、DOM 高亮与页面画面"| Orch

    Orch <-->|"3. 自然语言交互 + 渐进式 Graph Patch 动画上屏"| Agent
    Agent <-->|"4. 页面勘探 (DOM 蒸馏 / API 嗅探) + 选择器实测 + 子图试跑自愈"| Act
```

### 2. 技术栈选型建议

| 模块 | 推荐技术栈 | 选型理由 |
| :--- | :--- | :--- |
| **`geefox-orchestrator`** | **React 19 + TypeScript 5 + Vite + `@xyflow/react` (v12) + Zustand + TailwindCSS + shadcn/ui + Monaco Editor** *(备选：Vue 3.5 + `@vue-flow/core`)* | `@xyflow/react` v12 原生支持嵌套容器子图（Subflows，完美承载循环体/Tab 作用域/Try-Catch 块）、动态节点尺寸测量与高性能边渲染，是 Dify / Langflow 等新一代编排器的工业标杆。 |
| **`geefox-actuator`** | **Python 3.12+ (`uv`) + Playwright Async API + Pydantic v2 + JMESPath + FastAPI (WS/SSE) + Typer (CLI)** | 纯净零中间件依赖（无 Kafka/Redis/S3/ORM），既可作为轻量 Python 库/CLI 独立运行 `GFlow JSON`，也可启动交互式调试服务支撑前端单步运行与选择器实时探测。 |
| **`geefox-agent`** | **Python 3.12+ + OpenAI-Compatible Async SDK (支持任意主流大模型) + Actuator Recon Toolkit + Structured Graph Patch Engine** | 摒弃脆弱的文本代码块解析，基于原生 Tool Calling + 结构化 Graph Patch 事件流，直接复用 `geefox-actuator` 浏览器会话完成“勘探 → 生成 → 实跑验证 → 自愈”闭环。 |

---

## 三、核心创新一：`GFlow IR v1` 数据流转与参数系统重设计

为彻底解决“节点上下游数据选择难用、嵌套作用域混乱、参数死板”问题，我们设计**“控制流 + 词法作用域容器 + 静态/动态双态 Schema 推导”**模型：

### 1. 语义化节点 Slug 与自动重构
- 彻底废弃在表达式中暴露 `${node_174123456_1}`。
- 每个节点创建时自动分配可读语义标识（Slug），例如 `open_list`、`extract_cards`、`next_page`（用户与 Agent 均可自定义，重命名节点 Slug 时编排器**自动全局重构**所有下游引用）。

### 2. 统一参数包装器 `ValueOrRef<T>`（字面量 / 引用 / 表达式三态无缝切换）
所有节点参数（无论字符串、数字、布尔、数组、字典还是定位器）底层统一遵循类型化绑定结构，不再靠脆弱的字符串正则硬凑：
- **`literal`（字面量/混合模板模式）**：输入框内输入 `/` 或 `{` 即刻在光标处弹出**拓扑可达变量浮层**；选中的变量在 UI 中渲染为彩色语义胶囊（如 `[📦 extract_cards ▸ items]`），支持点选展开子字段，彻底杜绝拼接错位。
- **`ref`（精确类型直连模式）**：针对 `number`、`boolean`、`array`、`object` 等非文本参数，一键切换为“引用上游”，下拉树**自动按目标类型高亮兼容输出**（例如循环节点的 `items` 参数只高亮产出 `Array<T>` 的上游端口）。
- **`expr`（安全表达式模式）**：采用统一、跨前后端一致的 **JMESPath + 沙箱表达式（如 `length(extract_cards.items) > 0`）**，前后端语法 100% 统一，彻底消灭 Python `eval()` 安全隐患与 JS/Python 语法混用闹剧。

### 3. 实时拓扑作用域计算与 Schema 穿透推导
`geefox-orchestrator` 内置轻量级 **DAG 类型推导器 (`ScopeAnalyzer`)**：
1. **严格上游过滤**：仅收集当前节点在控制流 DAG 上的**必经/可达祖先节点**输出 + **外层包裹容器（Loop / Tab / TryCatch）注入的作用域变量** + **全局输入参数 (`$input`)** 与**工作流累加器 (`$state`)**。下游节点与旁路无关分支绝对不可见。
2. **动态结构推导**：
   - 当用户在 `extract.structured`（结构化提取）节点中配置了 `title (string)`、`url (url)`、`date (string)` 三个字段并开启列表模式时，该节点的输出 Schema 实时推导为 `Array<{ title: string, url: string, date: string }>`。
   - 当该输出传入下游 `control.loop`（`forEachData` 模式）时，循环容器自动向内部子节点暴露作用域变量 `$loop`（或具名 `$card_loop`），其 `item` 字段精确继承 `{ title: string, url: string, date: string }` 类型！循环内部点击变量选择器即可直接点选 `$card_loop.item.url`！
3. **试跑样本值伴随预览 (Live Data Pinning)**：
   - 借鉴 n8n 交互精髓，任何节点单步执行或试跑一次后，其真实输出样本会缓存在画布上下文中；在下游配置变量映射时，选择器每个字段旁直接展示**上一次抓取的真实样本值**（例如 `url: "https://example.com/p/42"`），所见即所得。

### 4. 容器化作用域（告别满屏飞线与手填 `targetPage`）
将原本极易出错的成对节点与循环回边升级为**可视化嵌套容器节点（Scoped Group Nodes）**：
- **循环容器 (`control.loop`)**：内部包裹循环体子图，天然隔离每次迭代上下文；嵌套循环通过容器 Slug 自动区分（`$outer_loop.item` vs `$inner_loop.item`），绝不覆盖。
- **新标签页 / 弹窗作用域 (`page.tab_scope`)**：包裹需要再新 Tab 或点击弹出窗口（Popup）中执行的子流程，进入容器自动切入新 Page，离开容器自动关闭回收并切回原 Page，彻底砍掉所有节点顶部的 `targetPage` 冗余输入框（仅在高级折叠区保留显式 `pageRef` 覆写能力供极少数交叉多页协同场景使用）。
- **异常捕获容器 (`control.try_catch`)**：包裹任意数量的子节点，容器内**任何层级节点**抛错均精准跳转至容器自身的 `Catch` 分支并注入结构化 `$error { nodeId, type, message, url, screenshot }`。

---

## 四、核心创新二：高自由度 Playwright 节点体系重构（6 大类 20 个正交节点）

遵循 **“高频场景零代码一步到位、复杂边缘场景 100% 释放 Playwright 原生自由度”** 原则，将原本零碎残缺的 46 个节点收敛重构为 **20 个高内聚、正交可组合的核心节点**，并抽取两大公共能力组件：

### 公共能力基座
1. **复合定位器构建器 (`SmartLocator`)**：所有涉及元素的节点共享。
   - 支持 **7 种原生策略**：`CSS`、`XPath`、`Role`（含 `name`/`exact`）、`Text`、`Label`、`Placeholder`、`TestId`。
   - 支持 **Playwright 链式过滤与作用域组合**：相对父元素（如循环当前元素 `$loop.element`）、穿透 `iframe` 选择器前缀（无需单独切 Frame 节点即可直接定位 iframe 内元素！）、`hasText` / `has` 过滤、`nth`（首个/末个/指定下标）、以及**多候选降级选择器队列（Fallback Selectors）**。
   - 支持 **一键实时高亮校验**：在编排器面板点击“定位测试”，实时在连接的调试浏览器中高亮匹配元素并显示匹配数量 `Matched: 12`。
2. **通用节点执行策略 (`NodeRuntimePolicy`)**：每个节点高级Tab标配，无需额外拖节点：
   - 超时控制 (`timeoutMs`)、失败重试 (`retryCount` + 退避间隔)、异常处理策略 (`fail` 中断 / `continue_with_null` 忽略继续 / `fallback_value` 默认值)、执行前后拟人随机微停顿 (`jitterDelayMs`)。

### 全新 20 个核心节点全景表

| 分类 | 节点标识 (`type`) | 节点名称 | 核心能力与相比旧版的质变升级 | 输出 Schema |
| :--- | :--- | :--- | :--- | :--- |
| **1. 会话与环境** | `flow.start` | **流程入口与环境** | 定义工作流外部入参（`$input`）、初始化累加器状态（`$state`）、视口/UA/Locale/Timezone、代理、注入 Cookie/`storageState` 会话、静态资源加速拦截（如屏蔽图片/字体/媒体）。 | `{ input, env }` |
| | `page.navigate` | **页面导航** | 集成 `goto` / `reload` / `goBack` / `goForward`，支持 `waitUntil`、自定义 `Referer`，并可选**同步捕获首屏匹配的 API 响应**。 | `{ url, title, status, response? }` |
| | `page.tab_scope` | **多页签 / 弹窗作用域** | 容器节点：支持“主动新建 URL 页签”或“包裹触发动作并通过 `expect_popup()` 无竞态捕获新窗口”，子图执行完自动关闭页签释放资源。 | 子图汇总输出 |
| | `page.network_tap` | **网络监听与路由** | 零竞态网络神器！支持①开启后台**网络嗅探环形缓冲区**（按 URL 通配符/正则持续收集 XHR/Fetch JSON 响应供后续随时提取）；②Mock 响应或中止特定请求；③动态注入全局请求头。 | `{ tapId }` |
| **2. 页面交互** | `interact.click` | **智能点击** | 支持单/双/右键、修饰键、滚动至可见；**内置前置动作守卫（Action Guards）**：可在点击前预挂载 `Dialog` 处理器（解决 `0.1s` 弹窗 Bug）或包裹 `expect_response` / `expect_download`，彻底根除串行竞态！ | `{ clicked, dialogMessage?, response?, download? }` |
| | `interact.input` | **文本输入与按键** | 合一覆盖瞬间填充 (`fill`)、拟人逐字键入 (`pressSequentially` 带随机键间延迟)、清空输入、以及组合快捷键 (`Enter` / `Control+A` 等)。 | `{ value }` |
| | `interact.form` | **表单控件与上传** | 原生 `<select>` 下拉选择（按 value/label/index）、复选框/单选框勾选 (`setChecked`)、本地/临时文件上传 (`setInputFiles`)。 | `{ selected }` |
| | `interact.scroll_mouse` | **滚动与鼠标动作** | 支持窗口/局部滚动容器滚动、滚动至元素、悬停 (`hover`)、拖拽 (`dragAndDrop`)，以及爬虫高频刚需 **“触底懒加载滚动（Scroll Until Idle / Max N）”**。 | `{ scrollCount, reachedBottom }` |
| | `interact.dom_patch` | **DOM 净化与修改** | 参数化安全执行（杜绝引号注入报错）：一键批量移除遮挡弹窗/Cookie 横幅、修改元素属性或注入自定义样式。 | `{ affectedCount }` |
| **3. 同步等待** | `wait.until` | **多模态智能等待** | 统一等待节点：等待元素状态 (`visible`/`hidden`/`attached`/`detached`)、URL 变化、网络空闲、JS 函数条件（完整支持 `raf`/间隔轮询与变量传参）或拟人随机延时。 | `{ matched, elapsedMs }` |
| **4. 数据提取** | `extract.structured` | **结构化提取 (王牌)** | **彻底取代 90% 手写代码场景！** 支持①**详情页单对象模式**与②**列表页多卡片模式**（先定卡片容器 Locator，再配多个相对子字段）。每个字段支持 `text`/`html`/`attr`/`prop`/`resolvedUrl`（自动将相对路径转为完整绝对 URL！）、默认值与内置清洗管道（去空白、正则、转数字、日期标准化）。 | `T` 或 `Array<T>`（精确推导字段 Schema） |
| | `extract.scalar` | **单值与状态提取** | 轻量快速提取单个值或列表：文本、属性、HTML、表单值、匹配元素计数 (`count`)、元素是否存在/可见 (`boolean`)、页面 URL/Title、Cookies 或 `localStorage`/`sessionStorage`。 | 对应标量或数组类型 |
| | `extract.api_tap` | **接口缓冲提取** | 从 `page.network_tap` 捕获的后台 XHR/Fetch 响应队列中读取 JSON 数据，并内置 **JMESPath** 表达式直接抽取出目标列表或字段，应对复杂 SPA 加密渲染如履平地。 | `any`（支持样本自动推导 Schema） |
| | `extract.media` | **媒体快照与下载** | 页面/元素截图、导出 PDF、或会话级文件下载（支持点击下载 `expect_download` 与复用浏览器 Cookie 的原生 `fetch` / `request` 下载），统一交由可插拔本地 `ArtifactStore` 落盘并返回标准文件句柄（零 S3 强绑）。 | `{ uri, path, mimeType, size, sha256 }` |
| **5. 流程控制** | `control.branch` | **多路条件分支** | 可视化条件组合器（等于、包含、正则、非空、大于、页面存在某元素等）+ 安全表达式模式，支持 `If / Else If * N / Else` 多分支输出端口。 | 分支路由 |
| | `control.loop` | **全能循环容器** | 支持 **4 种爬虫原生循环模式**：① `forEachData`（遍历数据数组，可选独立页签池并发）；② `forEachElement`（直接遍历页面实时 `Locator` 元素列表）；③ **`pagination`（内置自动翻页循环：执行提取 → 点击下一页/加载更多 → 按钮消失或禁用或达最大页数自动退出！）**；④ `while / count`。内置迭代累加出口！ | `Array<IterResult>` |
| | `control.loop_exit` | **跳出 / 继续循环** | 支持 `Break`（终止当前循环）与 `Continue`（跳过本次迭代进入下一轮），精确作用于最近一层或指定外层循环容器。 | 控制信号 |
| | `control.try_catch` | **异常捕获作用域** | 容器节点：捕获内部任意深度子节点异常并路由至 `Catch` 恢复流程，彻底修复原版形同虚设的异常捕获。 | `{ ok, error? }` |
| **6. 数据与扩展** | `data.transform` | **数据转换与状态写入** | 更新工作流状态变量 `$state`（如向数据集追加/按主键去重合并记录，完美解决跨循环状态持久化！）、JMESPath 映射过滤、数组拍平、正则/JSON 解析。 | 转换后结构 |
| | `code.script` | **高自由度脚本扩展** | 双引擎逃生舱：① **Browser JS**：`async ({ args }) => { ... }` 原生传参在页面执行；② **Playwright Python**：`async def run(ctx):` 直接操控 `ctx.page`、`ctx.context`、`ctx.vars`，并支持声明返回 Schema 供下游继续可视化点选！ | 自定义声明 Schema |
| | `output.emit` | **标准数据交付** | 纯净爬虫终点（支持在循环内流式 `emit` 单条记录或在末尾一次性输出）：输出至返回结果集、本地 `JSON / JSONL / CSV` 文件或可选标准 HTTP Webhook，**零 Kafka/IOC 业务污染**。 | `{ emittedCount }` |

*(注：共 21 个正交节点，全面覆盖并远超原 46 个节点的有效能力边界。)*

---

## 五、三大子工程详细设计

### 1. `geefox-orchestrator`（前端可视化流程编排工作台）

#### UI/UX 全新布局设计
摒弃传统后台管理系统的局促抽屉，采用对标 **n8n + Playwright Trace Viewer** 的全屏沉浸式 IDE 布局：
- **左栏：语义化节点面板与工作流状态树**
  - 按 6 大场景分组 + 拼音/英文模糊秒搜（快捷键 `/` 或双击画布空白处直接唤起快速插节点菜单）。
  - **Variables & State 面板**：一目了然查看全局入参 `$input`、跨循环累加器 `$state` 以及各节点语义 Slug 输出树。
- **中区：高信息密度双轨画布 (`@xyflow/react`)**
  - **高可读节点卡片**：不再只显示干瘪的标题！卡片正面直接展示核心摘要（如目标 URL、选择器预览 `.article-item > h2`、输出字段徽标 `title | url | date`、以及执行耗时与条数徽标 `✓ 20 items · 142ms`）。
  - **可视化嵌套容器**：循环、多页签、异常捕获以半透明分组容器直观呈现作用域边界。
  - **一键自布局与静态诊断**：基于 `ELKjs` / `dagre` 自动排版；底部实时静态检查器（未连接孤岛、缺失必填项、引用了已删除变量等实时标红定位）。
- **右栏（可切换双模式）：智能配置检查器 / `geefox-agent` 协同副驾**
  - **节点检查器**：三段式清晰结构 `Input (上游上下文预览) → Parameters (配置表单 + 光标级变量胶囊选择器) → Output (Schema 与最近一次试跑真实 JSON 结果对照)`。
- **底栏 / 分屏：交互式实时浏览器预览与全链路 Trace 回放器**
  - 支持连接本地或远端 `geefox-actuator` 调试会话，实时查看当前浏览器画面、开启 **“点选网页元素自动生成高质量选择器（Element Inspector）”**、支持 **“单步运行此节点 (Run Step)”** 与逐帧快照回放。

---

### 2. `geefox-actuator`（Playwright 核心执行引擎）

#### 核心架构分层
```mermaid
flowchart LR
    IR["GFlow IR JSON"] --> Compiler["1. GraphCompiler (拓扑校验 & Schema 校验)"]
    Compiler --> Plan["Executable Graph"]
    Plan --> Kernel["2. ExecutionKernel (协程调度 & 词法作用域栈)"]
    Kernel --> Scope["Hierarchical Scope ($input / $state / $loop / NodeOutputs)"]
    Kernel --> PW["3. PlaywrightSessionManager (Page 栈 / Frame 解耦 / NetworkTap / ArtifactStore)"]
    Kernel --> Bus["4. EventStreamBus (实时推送 Trace / 快照 / 产出数据)"]
```

- **彻底修复作用域与并发安全 (`ScopeManager`)**：
  - 区分 **只读词法继承作用域**（`$loop.item`、局部临时输出）与 **显式协程安全状态槽**（`$state`，内置 `asyncio.Lock` 支持并发循环安全 `append` / `upsert_by_key` 去重累加），彻底消灭“循环内改变量白改”和“并发循环写乱列表”两大顽疾。
- **彻底解耦 `Page` 与 `Frame` (`TargetResolver`)**：
  - `Page` 实例永远是真实的 Playwright `Page`；`iframe` 通过 `SmartLocator` 中的 `frameChain` 在定位阶段解析为 `FrameLocator`，绝不污染 `Page` 引用。
- **双运行模式**：
  1. **Headless / Headful 批处理与 SDK 模式**：一行命令 `geefox-actuator run workflow.json -i '{"keyword":"AI"}' -o result.jsonl`，或 Python 代码 `await Actuator().run(workflow, inputs={...})` 直接嵌入任何外部系统（如果原项目需要发 Kafka，只需在外部消费 `Actuator` 产出的异步数据流即可，核心零污染！）。
  2. **Interactive Debug Session 模式（服务于 Orchestrator 与 Agent）**：维护长生命周期浏览器会话（Session），允许对正在打开的页面增量执行单个节点、测试选择器、提取 DOM 摘要，毫秒级即时反馈，无需每次调试都重启浏览器从头跑！

---

### 3. `geefox-agent`（页面结构理解与渐进式规则生成智能体）

完全重写智能体工作机制，告别“盲猜选择器 + Markdown 贴代码”：

#### 四阶段闭环工作流 (Recon → Plan → Visual Step-Build → Verify & Self-Heal)
```mermaid
sequenceDiagram
    participant U as 用户 / Orchestrator 画布
    participant A as geefox-agent (智能体)
    participant E as geefox-actuator (实时浏览器会话)

    U->>A: 输入目标 URL 与采集诉求 (如: 抓取列表标题/链接/时间并翻 3 页，进详情抓正文)
    A->>E: 1. recon_inspect_page(url) 自动导航并勘探页面
    E-->>A: 返回蒸馏 DOM 骨架 + 自动识别重复卡片容器 + 翻页特征 + 捕获的 XHR JSON 接口列表
    A->>E: 2. test_selectors(candidates) 在真机验证候选选择器
    E-->>A: 返回真实命中数 (matchCount=20) 与前 3 条真实提取样本
    A->>U: 展示页面结构理解摘要，开始逐步推送结构化 GraphPatch 事件
    loop 逐步可视化生成最优节点
        A->>U: SSE Event: patch_graph (add_node / connect_edge / auto_layout)
        Note over U: 画布丝滑动画插入节点、自动排版并展示实测样本徽标
    end
    A->>E: 3. dry_run_workflow(maxIterations=2) 触发真机试跑验证
    E-->>A: 实时返回每个节点的执行状态与产出数据 (若某步被弹窗遮挡或字段为空则精确报错)
    opt 自动自愈修正
        A->>E: 分析失败快照，测试修复选择器或插入 dom_patch 节点
        A->>U: SSE Event: patch_graph (update_node / insert_node) 实时修正画布规则
    end
    A->>U: 完成最优规则交付，用户可一键微调或直接导出运行
```

#### `geefox-agent` 的三大独门武器
1. **爬虫专用 DOM 蒸馏算法 (`DOMDistiller`)**：
   - 不向大模型倾倒几百 KB 原始 HTML，而是在浏览器端运行轻量结构聚类脚本：剥离无意义 SVG/样式噪点，自动折叠重复兄弟节点并标注重复频次（如 `ul.news-list > li.item [×25]`），同时计算候选选择器的**语义稳定性评分**（优先 `data-*` / 语义 class / `role`，规避脆弱的 `:nth-child(7) > div > div` 与混淆哈希类名）。
2. **API 优先嗅探能力 (`API vs DOM 决策`)**：
   - 勘探阶段自动挂载 `NetworkTap`。如果发现目标页面是由干净的 JSON 接口渲染的，Agent 会主动采用或推荐更稳、快 10 倍的 `page.network_tap` + `extract.api_tap` 规则，而非死磕复杂 DOM。
3. **最优节点编排准则（内置规则编译器约束）**：
   - 优先生成 1 个 `extract.structured` 节点一次性提取卡片内全部字段（绝不傻瓜式连摆 6 个 `get_text`）；
   - 翻页优先使用 `control.loop (pagination 模式)`；
   - 每次发出 `GraphPatch` 前先过一遍 `protocol` Schema 校验，确保画布上的节点 ID、边端口与下游 `${slug.field}` 引用 **100% 合法且立即可跑**。

---

## 六、分阶段实施路线图 (Implementation Roadmap)

在您确认本方案后，我们将按以下 **5 个里程碑阶段** 高质量落地代码：

1. **Phase 1：工程脚手架与 `protocol` 核心契约层搭建**
   - 初始化 `geefox-core` 目录结构（`protocol/`、`geefox-actuator/`、`geefox-orchestrator/`、`geefox-agent/`）。
   - 完成 `GFlow IR v1` JSON Schema、21 个核心节点的元数据契约（`node-specs.json`）与类型系统定义。
2. **Phase 2：`geefox-actuator` Playwright 执行内核与交互式调试服务**
   - 实现安全模板/表达式解析器、词法作用域与并发安全 `$state` 管理器、`SmartLocator` 构建器。
   - 完整实现 6 大类 21 个高可靠节点执行器（含无竞态弹窗/下载/网络嗅探、结构化多字段提取、自动翻页循环、真实嵌套 Try-Catch）。
   - 提供 CLI 命令行入口、Python SDK 以及支持单步执行/元素实时探测的 FastAPI + WebSocket 调试服务。
   - 编写本地测试靶场页面与核心节点自动化测试集，确保**每一个节点 100% 真实可用**。
3. **Phase 3：`geefox-orchestrator` 全新可视化编排工作台**
   - 搭建现代编排画布（自定义高密度节点卡片、嵌套循环/页签/异常容器节点、自动布局、撤销重做、静态错误诊断）。
   - 实现核心亮点：**拓扑感知 + Schema 属性树展开 + 试跑样本预览的变量胶囊选择器**，以及 `ValueOrRef` 多态参数编辑器。
   - 联调 `geefox-actuator` 实时调试面板（单步试跑、节点状态流式高亮、实时画面预览与点选元素生成选择器）。
4. **Phase 4：`geefox-agent` 页面理解与渐进式规则生成智能体**
   - 实现 `DOMDistiller`（重复列表结构识别与稳定选择器打分）与网络接口嗅探工具集。
   - 实现多轮 Tool-Calling 勘探循环、结构化 `GraphPatch` 流式协议与试跑自愈逻辑。
   - 在 `geefox-orchestrator` 右侧集成 Agent 协同面板，实现“输入网址 → 自动爬一遍理解结构 → 画布逐步长出最优流程图 → 自动试跑验证”的完整丝滑体验。
5. **Phase 5：端到端联调、示例模板与开发文档**
   - 内置典型场景开箱示例（列表分页抓取、列表进详情多页签并发抓取、SPA 接口嗅探抓取、滚动懒加载抓取），完成端到端验收。
