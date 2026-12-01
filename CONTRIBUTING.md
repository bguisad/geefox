# 贡献指南 / Contributing to GeeFox

感谢您关注并参与 **GeeFox**（`gee-fox/geefox`）的改进与共建。无论是提交问题反馈、功能建议、完善中英文文档、分享自定义复合节点（`.gfn`），还是提交代码修复与新特性，我们都非常欢迎。

---

## 一、如何参与贡献

1. **问题反馈与咨询**：如在使用 GeeFox Desktop 过程中遇到 Bug、兼容性异常或环境配置疑问，请优先前往 [Issue 选择页面](https://github.com/gee-fox/geefox/issues/new/choose) 使用对应模板提交：
   - **问题反馈 / Bug Report**：请附带操作系统与架构、安装包来源版本、浏览器运行环境、复现步骤与脱敏后的 `logs/` 日志。
   - **功能建议 / Feature Request**：请清晰说明业务使用场景、痛点及期望交互方式。
   - **使用咨询 / Usage Question**：提问前建议先查阅 [README 使用指南](./README.md)。
   - **安全漏洞上报**：发现安全隐患请**勿**在公开 Issue 披露，请按 [SECURITY.md](./SECURITY.md) 的指引私密联系 `feedback@geefox.org`。
2. **文档与体验优化**：修正中英文 README、使用说明示例、界面文案歧义或翻译细节。
3. **代码与自定义节点贡献**：修复缺陷、增强浏览器执行稳定性、补充连接器适配器或提升前端交互体验。

---

## 二、提交 Pull Request 规范

1. **Fork 与独立分支**：从最新 `main` 分支 Fork 并创建语义化分支（如 `fix/proxy-timeout` 或 `feat/new-connector`）。
2. **聚焦单一变更**：每个 Pull Request 尽量只解决一个明确问题或实现一项独立功能，提交信息清晰描述改动动机。
3. **提交前自检与脱敏**：
   - 确认修改已按实际运行场景完成基本验证；
   - 严禁提交任何个人 API Key、GitHub Token、代理账号密码、个人隐私路径、本地数据库快照或二进制安装包缓存。
4. **使用 PR 模板**：发起 Pull Request 时请按 [PULL_REQUEST_TEMPLATE.md](./.github/PULL_REQUEST_TEMPLATE.md) 勾选验证项并关联对应 Issue。

---

## 三、双重许可下的贡献条款

为确保 GeeFox 在 **非商业源码许可 + 商业授权（Dual License）** 模式下合规持续演进，凡向本仓库提交任何源代码、文档或资源修改（包括但不限于 Pull Request、Patch 或 Issue 中的代码片段），提交人即确认并同意以下条款：

1. 您有权提交该贡献内容（属于您的原创成果，或您已获原版权方允许按本条款提交的合法授权内容）。
2. 您授予项目维护方 **`geefox.org`** 非排他、全球性、免版税、可转授权的许可，允许将您的贡献随 GeeFox 一并依据 [LICENSE](./LICENSE)（GeeFox 双重许可协议，含非商业源码可用条款及商业授权许可，中文参考参见 [LICENSE.zh-CN.md](./LICENSE.zh-CN.md)）进行使用、修改、集成与分发。

---

## English Summary

Thank you for contributing to **GeeFox** (`gee-fox/geefox`)!

- **Reporting Bugs & Proposals**: Please submit via our structured [GitHub Issue Templates](https://github.com/gee-fox/geefox/issues/new/choose) (Bug Report, Feature Request, or Usage Question). Search existing issues first and redact any API keys, tokens, or proxy credentials from logs/screenshots. Report security vulnerabilities privately per [SECURITY.md](./SECURITY.md) (`feedback@geefox.org`).
- **Pull Requests**: Fork from `main`, use a focused branch, keep PRs concise and verified locally, avoid committing build artifacts or sensitive paths, and complete [PULL_REQUEST_TEMPLATE.md](./.github/PULL_REQUEST_TEMPLATE.md).
- **Dual License Contributor Agreement**: By submitting a contribution to this repository, you confirm that you have the right to contribute the work and grant `geefox.org` a non-exclusive, worldwide, royalty-free, sublicensable license to use, modify, integrate, and distribute your contribution under the GeeFox Dual License ([LICENSE](./LICENSE) / [LICENSE.zh-CN.md](./LICENSE.zh-CN.md), covering both the Non-Commercial Source-Available License and the Commercial License).

Contact: `feedback@geefox.org` · [https://geefox.org](https://geefox.org)
