# Keepygaga Agent Entry

## Scope and authority

- Keepygaga 是独立的 Agent 核心记忆仓库；Knowledge/RAG 属于 sibling repo `keepygaga-knowledge`，两者不得建立 Python 运行依赖。
- Vault `agents-memory/` Markdown 是唯一核心记忆真源；代码、CLI 输出和测试裁决当前行为。
- `README.md` 面向首次使用者，不是 agent 默认项目真源。

## Repo-native context

- 讨论领域词或页面/Fact 边界时读 `CONTEXT.md`。
- 修改核心记忆模型、托管块、sync、写入边界或宿主集成时读 `docs/architecture.md`。
- 修改验证、Doctor、smoke、失败分流或证据路由时读 `docs/operations.md`。
- 修改托管块里的 Agent Contract 时读 `docs/agent-contract.md`。
- 安装、升级或修复宿主接线时先按用户请求确定目标 Agent；默认只处理当前工作的 Agent，只有用户明确要求时才加入其他目标；例外是 `install` 会同时删除其他已记录宿主中 Keepygaga 自有的 Hook 命令，并把托管块同步到所有已记录宿主。用户入口为 `keepygaga install|status|repair|upgrade|uninstall|sync|check|doctor`，确定性专家入口为 `keepygaga host setup|uninstall codex|claude-code|workbuddy|grok|hermes|antigravity`；`antigravity` 指 Antigravity CLI，不等同于 Gemini CLI。卸载只拆除目标宿主的托管块、旧版 `keepygaga` MCP 注册和 Keepygaga 自有 Hook，卸载最后一个宿主时移除 LaunchAgent；不删除 Memory Root、产品配置、已授予的目录权限或其他 MCP/Hook。
- 追溯拆仓、旧 MCP Tool 或托管块交付的理由时读 `docs/adr/`；ADR 不覆盖当前代码与测试。
- 长期上下文只在本 repo 维护；Vault 中已退役的旧项目上下文只作历史归档，不能成为当前 Authority。

## Project constraints

- Python `3.12+`；优先使用 repo `.venv/`。
- 产品、发行包、Python 包、CLI、配置、环境变量、schema 与代码标识统一使用 Keepygaga / `keepygaga`。
- 不提供 MCP Server 或 Hook；Agent 用原生文件工具直接读写 Memory Root。旧版 `keepygaga` MCP 注册与 Hook 只按所有权移除，不保留兼容入口。
- 固定页只有 `profile.md` 与 `preferences.md`；动态页只允许 `topics/*.md`、`areas/*.md` 的直属 Markdown，文件名为小写 kebab-case；人物统一写入 `topics/people.md`，`people/` 下的 Markdown 不索引，由 `check` 报告为位置错误。
- 规范 frontmatter 只有 `description`、`aliases`；正文只允许单行 `- [stated|observed] content [YYYY-MM-DD]` Fact，旧的无日期 Fact 继续兼容。旧页面的 `name`、`sources` 可读，`check` 报告为待规范化。
- `contracts/core-memory-v2/` 是页面格式的版本化 consumer contract；页面格式变化必须同步 fixture，并由本仓测试裁决解析/渲染与 fixture 一致。
- `keepygaga sync` 把托管块写入每个已记录宿主的全局规则入口，只替换块内内容，内容未变时不写文件。块内依次为 Agent Contract、Profile、Preferences 与 Memory Index。渲染后的块不超过 `[memory.limits] block_bytes`（默认 8192 UTF-8 字节）：超限先去 aliases，再去 description；仍超限时保留上一次合规的块并加一行提示，永不写入更大的块。
- 格式错误只报告不阻止；单页出错不影响其他页的渲染。`check` 只读，`doctor` 调用它并报告宿主块是否过期。
- 记忆写入规则（归属、basis、收敛、删除授权、项目索引）在 Agent Contract 中，由 Agent 遵守，Keepygaga 不在写入时强制。
- install 给每个宿主开 Memory Root 写权限，宿主已有时不改；只配置已核实的配置项（Codex `sandbox_workspace_write.writable_roots`、Claude Code `permissions.additionalDirectories`）。
- macOS 上 install 安装用户级 LaunchAgent，在 Memory Root 变化时运行 `sync`，并用 `StartInterval` 兜底原地改写；其他平台不装监视器。
- 测试必须把 HOME 和所有宿主目录隔离到临时目录，并替换 `launchctl`；`tests/conftest.py` 的 autouse fixture 负责这一点，不得绕过。
- `keepygaga.toml` 与 `.venv/` 是本机产物，不提交；密钥不得进入日志、Doctor、文档或测试 fixture。

## Commands and verification

- 安装：`uv sync`
- 默认验收：`uv run python scripts/smoke_sync.py`
- 测试：`uv run pytest -q`
- 静态检查：`uv run ruff check . && uv run pyright`
- 诊断：`uv run keepygaga doctor --json`
- 格式检查：`uv run keepygaga check`
- 初始化：`uv run keepygaga memory init`
- 必需检查无法运行时，报告命令、阻塞和剩余不确定性。

## Context change gate

- Run 不进入长期上下文；Artifact 留在代码、配置和测试；Evidence 保留原始输出或可复现命令。
- 稳定领域词更新 `CONTEXT.md`；核心记忆语义、托管块、所有权和集成边界更新 `docs/architecture.md`；验证策略与证据路由更新 `docs/operations.md`；符合门槛的难改取舍写入 `docs/adr/`。
- 精确参数与当前运行状态留在代码、测试、配置和现场系统，不复制进长期上下文。
