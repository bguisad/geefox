import { createRoot } from "react-dom/client";
import { ConfigProvider } from "@arco-design/web-react";
import zhCN from "@arco-design/web-react/es/locale/zh-CN";
import { App } from "./App";
import "@arco-design/web-react/es/Button/style/css.js";
import "@arco-design/web-react/es/Card/style/css.js";
import "@arco-design/web-react/es/DatePicker/style/css.js";
import "@arco-design/web-react/es/Image/style/css.js";
import "@arco-design/web-react/es/Input/style/css.js";
import "@arco-design/web-react/es/InputNumber/style/css.js";
import "@arco-design/web-react/es/Modal/style/css.js";
import "@arco-design/web-react/es/ResizeBox/style/css.js";
import "@arco-design/web-react/es/Select/style/css.js";
import "@arco-design/web-react/es/Switch/style/css.js";
import "@arco-design/web-react/es/Table/style/css.js";
import "@arco-design/web-react/es/Tabs/style/css.js";
import "@arco-design/web-react/es/Tag/style/css.js";
import "@arco-design/web-react/es/TimePicker/style/css.js";
import "@flowgram.ai/free-layout-editor/index.css";
import "./index.css";

// FlowGram's editor provider registers its renderer services during initialization.
createRoot(document.getElementById("root")!).render(
  <ConfigProvider locale={zhCN} size="small"><App /></ConfigProvider>,
);
