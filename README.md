# GeeFox Core

在可视化工作台中编排浏览器采集流程。Orchestrator 编辑 GFlow 工作流，Actuator 使用 Playwright 执行和调试，Agent 通过 OpenAI-Compatible 模型协助生成流程。三个服务共用 `protocol/` 中的 GFlow 和节点契约。

## 本地启动

需要 Python 3.12 及以上、[uv](https://docs.astral.sh/uv/)、Node.js 22 和 pnpm。先在项目根目录安装依赖和 Playwright Chromium。

```powershell
uv sync --locked --all-packages --all-extras
uv run playwright install chromium
pnpm --dir geefox-orchestrator install --frozen-lockfile
```

在三个终端分别运行以下命令。

```powershell
# 项目根目录，端口 8765
uv run geefox-actuator serve
```

```powershell
# 项目根目录，端口 8766
uv run geefox-agent
```

```powershell
# 项目根目录，端口 5173
pnpm --dir geefox-orchestrator dev
```

访问 [http://localhost:5173](http://localhost:5173)。左侧可载入示例模板。「流程」菜单提供最近草稿和 JSON 导入、导出，编辑过的流程会自动保存在当前浏览器。

工作台使用 Arco Design，编排画布由 FlowGram.AI 渲染。右上角可以切换亮色和深色，主题保存在当前浏览器。展开调试台后拖动顶部把手即可调整高度，也可以聚焦把手后按方向键。运行时画布上的「浏览器实况」会持续更新，点击放大按钮进入完整预览。

「样本试跑」可填写本次输入和记录上限，结果在工作台预览，输出节点的文件导出和 Webhook 会关闭。「正式运行」按流程配置执行，在运行中可以停止。执行失败时从调试台查看实际输入、输出和截图，修正节点后可从可用的失败检查点单步复验。

在中央工具栏切换到「浏览器预览」。「操作网页」可以点击、滚动和后退，「检查元素」可以查看选择器及 HTML 属性。结构化提取支持点选列表项和字段元素，配置后可以预览最多五条记录。

节点库支持按中文名称、节点标识和 Playwright 方法名搜索，按 `/` 可跳转到搜索框。元素文本、绝对链接、属性、计数、可见性、页面标题等读取操作以单独卡片展示，更多设置可在「高级读取参数」中查看。

使用「Agent 副驾」时，在「模型设置」中填入支持流式工具调用的服务地址、API Key 和模型名。也可以在启动 Agent 前设置 `GEEFOX_LLM_BASE_URL`、`GEEFOX_LLM_API_KEY` 和 `GEEFOX_LLM_MODEL`。面板保存的配置默认写入运行目录下的 `.geefox-agent-settings.json`，并优先于环境变量。

Agent 试跑失败时会读取实际输入、输出和循环项，并在可恢复的情况下从该步骤单步复验。通过试跑后，Agent 还会阅读样本并验收当前流程的输出。副驾显示本轮画布改动、字段前后值和验收结果，并支持定位节点和撤销本轮。[Agent 调试、节点拆分与自定义节点设计](docs/agent-debugging-and-node-design.md)

## 可视化封装节点

在画布选中同一作用域内的节点，右键「封装为节点」。设置公开输入和输出后，可以使用当前浏览器现场试跑、保存到节点库或导出 `.gfn`。保存后可选择替换原选区。另一个 Core 实例可以通过节点库的「安装节点」导入该文件。

节点包 v1 是一个包含 `manifest.json`、`node.json` 和 `graph.gflow.json` 的 ZIP 文件。Actuator 的 `GET /node-packages/schema` 提供字段规范。清单使用 `custom.<命名空间>.<节点名>` 和三段式版本，依赖固定为版本化类型与 SHA-256 内容摘要。公共契约声明入口、出口、参数、输出映射和页面前提。子图通过 `$input` 接收公开参数，容器内部的结果可以先写入封装本地状态，再映射为公开输出。

Actuator 将本地安装的包保存在产物目录下的 `node-packages/`。流程中每个实例记录精确版本和摘要，升级后原实例可以继续按锁定版本运行。节点库的移除按钮会清除该节点的已安装版本，已有流程在重新安装原包后可继续执行。

## 项目验证

```powershell
uv run pytest geefox-actuator/tests -q
pnpm --dir geefox-orchestrator build
```
