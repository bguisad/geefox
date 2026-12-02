import { getLocale, t } from "@/i18n";
import { GFlowWorkflow } from "@/protocol/types";
import { layoutGFlowNodes } from "./autoLayout";

export interface WorkflowTemplateEntry {
  key: string;
  title: string;
  badge: string;
  description: string;
  workflow: GFlowWorkflow;
}

function withLayout(wf: GFlowWorkflow): GFlowWorkflow {
  return {
    ...wf,
    nodes: layoutGFlowNodes(wf.nodes, wf.edges),
  };
}

function localizedWorkflowGetter(build: () => GFlowWorkflow): () => GFlowWorkflow {
  let cachedLocale: string | null = null;
  let cachedWorkflow: GFlowWorkflow | null = null;
  return () => {
    const locale = getLocale();
    if (!cachedWorkflow || cachedLocale !== locale) {
      cachedLocale = locale;
      cachedWorkflow = build();
    }
    return cachedWorkflow;
  };
}

const getPageOverviewWorkflow = localizedWorkflowGetter(() => ({
  version: "1.0",
  id: "tpl_page_overview",
  name: t("网页信息采集"),
  inputs: [],
  stateSchema: [],
  nodes: [
    {
      id: "start",
      slug: "start",
      type: "flow.start",
      label: t("浏览器入口"),
      position: { x: 0, y: 0 },
      config: { viewportWidth: 1440, viewportHeight: 900 },
    },
    {
      id: "open_page",
      slug: "open_page",
      type: "page.navigate",
      label: t("打开目标网页"),
      position: { x: 298, y: 0 },
      config: { action: "goto", url: "https://example.com/", waitUntil: "domcontentloaded" },
    },
    {
      id: "read_page",
      slug: "read_page",
      type: "extract.structured",
      label: t("提取标题与链接"),
      position: { x: 596, y: 0 },
      config: {
        mode: "single",
        fields: [
          { name: "title", selector: "h1", source: "innerText" },
          { name: "url", selector: "a[href]", source: "resolvedUrl", attribute: "href" },
        ],
      },
    },
    {
      id: "emit_result",
      slug: "emit_result",
      type: "output.emit",
      label: t("输出数据集"),
      position: { x: 596, y: 180 },
      config: { source: { $kind: "ref", path: "read_page" }, datasetName: "page_info" },
    },
  ],
  edges: [
    { id: "start_open", source: "start", target: "open_page" },
    { id: "open_read", source: "open_page", target: "read_page" },
    { id: "read_emit", source: "read_page", target: "emit_result" },
  ],
}));

const getPaginationListWorkflow = localizedWorkflowGetter(() =>
  withLayout({
    version: "1.0",
    id: "tpl_pagination_hn",
    name: t("Hacker News 多页热榜结构化采集"),
    description: t("零代码多页列表采集范例：演示 pagination 循环容器 + extract.structured + $state 去重累加。"),
    inputs: [{ name: "maxPages", type: "number", default: 2, description: t("最大抓取页数") }],
    stateSchema: [{ name: "items", type: "array", initialValue: [] }],
    nodes: [
      {
        id: "start",
        slug: "start",
        type: "flow.start",
        label: t("流程入口与环境"),
        position: { x: 0, y: 0 },
        config: { viewportWidth: 1440, viewportHeight: 900, blockResources: ["image", "font"] },
      },
      {
        id: "open_hn",
        slug: "open_hn",
        type: "page.navigate",
        label: t("打开资讯首页"),
        position: { x: 0, y: 0 },
        config: { action: "goto", url: "https://news.ycombinator.com/", waitUntil: "domcontentloaded" },
      },
      {
        id: "page_loop",
        slug: "page_loop",
        type: "control.loop",
        label: t("自动翻页循环"),
        position: { x: 0, y: 0 },
        config: {
          loopMode: "pagination",
          nextPageLocator: { strategy: "css", selector: "a.morelink", nth: "first" },
          pageWaitMs: 900,
          maxIterations: 2,
        },
      },
      {
        id: "extract_posts",
        slug: "extract_posts",
        type: "extract.structured",
        label: t("提取文章卡片列表"),
        parentId: "page_loop",
        position: { x: 0, y: 0 },
        config: {
          mode: "list",
          containerLocator: { strategy: "css", selector: "tr.athing", nth: "all" },
          limit: 15,
          skipEmptyRows: true,
          fields: [
            { name: "rank", selector: "span.rank", source: "innerText", transforms: ["toInt"] },
            { name: "title", selector: "span.titleline > a", source: "innerText", transforms: ["trim"] },
            { name: "url", selector: "span.titleline > a", source: "resolvedUrl", attribute: "href" },
            { name: "site", selector: "span.sitestr", source: "innerText", defaultValue: "self" },
          ],
        },
      },
      {
        id: "save_state",
        slug: "save_state",
        type: "data.transform",
        label: t("按 URL 去重写入 $state"),
        parentId: "page_loop",
        position: { x: 0, y: 0 },
        config: {
          operation: "upsertState",
          stateKey: "items",
          dedupeKey: "url",
          inputValue: { $kind: "ref", path: "extract_posts.items" },
        },
      },
      {
        id: "emit_posts",
        slug: "emit_posts",
        type: "output.emit",
        label: t("输出标准数据集"),
        position: { x: 0, y: 0 },
        config: {
          source: { $kind: "ref", path: "$state.items" },
          datasetName: "hn_posts",
          exportFormat: "jsonl",
        },
      },
    ],
    edges: [
      { id: "e1", source: "start", target: "open_hn" },
      { id: "e2", source: "open_hn", target: "page_loop" },
      { id: "e3", source: "extract_posts", target: "save_state" },
      { id: "e4", source: "page_loop", target: "emit_posts" },
    ],
  })
);

const getListToDetailWorkflow = localizedWorkflowGetter(() =>
  withLayout({
    version: "1.0",
    id: "tpl_list_detail",
    name: t("列表 → 详情多标签页穿透采集"),
    description: t("展示嵌套作用域下 `detail_loop.item.url` 的强类型穿透推导与自动标签页回收。"),
    inputs: [],
    stateSchema: [{ name: "articles", type: "array", initialValue: [] }],
    nodes: [
      {
        id: "start",
        slug: "start",
        type: "flow.start",
        label: t("入口环境"),
        position: { x: 0, y: 0 },
        config: { viewportWidth: 1440, viewportHeight: 900 },
      },
      {
        id: "open_index",
        slug: "open_index",
        type: "page.navigate",
        label: t("打开目录页"),
        position: { x: 0, y: 0 },
        config: { action: "goto", url: "https://quotes.toscrape.com/", waitUntil: "domcontentloaded" },
      },
      {
        id: "extract_links",
        slug: "extract_links",
        type: "extract.structured",
        label: t("提取名言与作者页链接"),
        position: { x: 0, y: 0 },
        config: {
          mode: "list",
          containerLocator: { strategy: "css", selector: "div.quote", nth: "all" },
          limit: 3,
          fields: [
            { name: "quote", selector: "span.text", source: "innerText", transforms: ["trim"] },
            { name: "author", selector: "small.author", source: "innerText", transforms: ["trim"] },
            { name: "authorUrl", selector: "span a", source: "resolvedUrl", attribute: "href" },
          ],
        },
      },
      {
        id: "detail_loop",
        slug: "detail_loop",
        type: "control.loop",
        label: t("遍历进入作者详情"),
        position: { x: 0, y: 0 },
        config: {
          loopMode: "forEachData",
          items: { $kind: "ref", path: "extract_links.items" },
          maxIterations: 3,
          concurrency: 2,
        },
      },
      {
        id: "open_author_page",
        slug: "open_author_page",
        type: "page.navigate",
        label: t("访问作者详情页"),
        parentId: "detail_loop",
        position: { x: 0, y: 0 },
        config: {
          action: "goto",
          url: "{{ detail_loop.item.authorUrl }}",
          waitUntil: "domcontentloaded",
        },
      },
      {
        id: "extract_bio",
        slug: "extract_bio",
        type: "extract.structured",
        label: t("提取作者生平详情"),
        parentId: "detail_loop",
        position: { x: 0, y: 0 },
        config: {
          mode: "single",
          fields: [
            { name: "bornDate", selector: ".author-born-date", source: "innerText" },
            { name: "bornLocation", selector: ".author-born-location", source: "innerText" },
          ],
        },
      },
      {
        id: "compose_row",
        slug: "compose_row",
        type: "data.transform",
        label: t("合并列表与详情字段"),
        parentId: "detail_loop",
        position: { x: 0, y: 0 },
        config: {
          operation: "composeObject",
          fields: [
            { key: "author", value: "{{ detail_loop.item.author }}" },
            { key: "quote", value: "{{ detail_loop.item.quote }}" },
            { key: "bornDate", value: "{{ extract_bio.bornDate }}" },
            { key: "authorUrl", value: "{{ detail_loop.item.authorUrl }}" },
          ],
        },
      },
      {
        id: "append_article",
        slug: "append_article",
        type: "data.transform",
        label: t("追加至 $state.articles"),
        parentId: "detail_loop",
        position: { x: 0, y: 0 },
        config: {
          operation: "upsertState",
          stateKey: "articles",
          dedupeKey: "authorUrl",
          inputValue: { $kind: "ref", path: "compose_row.value" },
        },
      },
      {
        id: "emit_articles",
        slug: "emit_articles",
        type: "output.emit",
        label: t("输出完整数据集"),
        position: { x: 0, y: 0 },
        config: { source: { $kind: "ref", path: "$state.articles" }, datasetName: "authors" },
      },
    ],
    edges: [
      { id: "e1", source: "start", target: "open_index" },
      { id: "e2", source: "open_index", target: "extract_links" },
      { id: "e3", source: "extract_links", target: "detail_loop" },
      { id: "e4", source: "open_author_page", target: "extract_bio" },
      { id: "e5", source: "extract_bio", target: "compose_row" },
      { id: "e6", source: "compose_row", target: "append_article" },
      { id: "e7", source: "detail_loop", target: "emit_articles" },
    ],
  })
);

const getApiNetworkTapWorkflow = localizedWorkflowGetter(() =>
  withLayout({
    version: "1.0",
    id: "tpl_api_tap",
    name: t("SPA 异步 API 嗅探提取范例"),
    description: t("适用于复杂虚拟列表或 Canvas/加密 DOM：直接拦截底层 XHR JSON 响应。"),
    inputs: [],
    stateSchema: [{ name: "items", type: "array", initialValue: [] }],
    nodes: [
      { id: "start", slug: "start", type: "flow.start", label: t("流程入口"), position: { x: 0, y: 0 }, config: {} },
      {
        id: "mount_tap",
        slug: "mount_tap",
        type: "page.network_tap",
        label: t("挂载 JSON 接口嗅探"),
        position: { x: 0, y: 0 },
        config: { mode: "bufferResponses", tapName: "quotes_api", urlPattern: "**/api/quotes*" },
      },
      {
        id: "open_spa",
        slug: "open_spa",
        type: "page.navigate",
        label: t("打开滚动加载页"),
        position: { x: 0, y: 0 },
        config: { action: "goto", url: "https://quotes.toscrape.com/scroll", waitUntil: "networkidle" },
      },
      {
        id: "scroll_feed",
        slug: "scroll_feed",
        type: "interact.scroll_mouse",
        label: t("触底滚动触发多页接口"),
        position: { x: 0, y: 0 },
        config: { action: "scrollToBottomUntilIdle", maxScrolls: 3, scrollPauseMs: 800 },
      },
      {
        id: "extract_api",
        slug: "extract_api",
        type: "extract.api_tap",
        label: t("JMESPath 投影接口数据"),
        position: { x: 0, y: 0 },
        config: {
          tapName: "quotes_api",
          consumeMode: "all",
          jmespath: "[].quotes[][].{text: text, author: author.name, tags: tags}",
        },
      },
      {
        id: "emit_api",
        slug: "emit_api",
        type: "output.emit",
        label: t("输出接口数据集"),
        position: { x: 0, y: 0 },
        config: { source: { $kind: "ref", path: "extract_api" }, datasetName: "spa_quotes" },
      },
    ],
    edges: [
      { id: "e1", source: "start", target: "mount_tap" },
      { id: "e2", source: "mount_tap", target: "open_spa" },
      { id: "e3", source: "open_spa", target: "scroll_feed" },
      { id: "e4", source: "scroll_feed", target: "extract_api" },
      { id: "e5", source: "extract_api", target: "emit_api" },
    ],
  })
);

export const BUILTIN_TEMPLATES: WorkflowTemplateEntry[] = [
  {
    key: "page_overview",
    get title() {
      return t("采集网页标题与链接");
    },
    get badge() {
      return t("入门");
    },
    get description() {
      return t("打开一个网页，读取主标题与首个链接，输出一个结构化数据集。");
    },
    get workflow() {
      return getPageOverviewWorkflow();
    },
  },
  {
    key: "pagination_list",
    get title() {
      return t("列表自动翻页 + 多字段结构化提取");
    },
    get badge() {
      return t("经典推荐");
    },
    get description() {
      return t("打开目标资讯页 → 自动循环点击「下一页」→ 在循环容器内一次性提取标题/绝对URL/热度并按 URL 去重汇总输出。");
    },
    get workflow() {
      return getPaginationListWorkflow();
    },
  },
  {
    key: "list_to_detail_tabs",
    get title() {
      return t("列表遍历 + 独立新标签页详情深采");
    },
    get badge() {
      return t("二级穿透");
    },
    get description() {
      return t("先提取列表链接，再通过数据遍历循环 + 新标签页作用域 (page.tab_scope) 逐条打开详情抓正文并自动关页。");
    },
    get workflow() {
      return getListToDetailWorkflow();
    },
  },
  {
    key: "api_network_tap",
    get title() {
      return t("SPA 动态渲染接口嗅探 (Network Tap + JMESPath)");
    },
    get badge() {
      return t("零竞态嗅探");
    },
    get description() {
      return t("提前挂载后台网络嗅探通道，导航或滚动触发异步 XHR 后，直接用 JMESPath 从原始 JSON 响应提取干净数据。");
    },
    get workflow() {
      return getApiNetworkTapWorkflow();
    },
  },
];

export function getBuiltinTemplates(): WorkflowTemplateEntry[] {
  return BUILTIN_TEMPLATES;
}
