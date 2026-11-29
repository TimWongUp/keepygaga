# Keepygaga

<p align="center">
  <img src="docs/assets/keepygaga-banner.zh-CN.png" alt="Keepygaga——给所有编码 Agent 一套少而准的共享核心记忆" width="100%">
</p>

[English](README.md) | [简体中文](README.zh-CN.md)

**给所有编码 Agent 一套少而准的共享核心记忆。**

AI 不是记得越多越好。把每次对话、临时状态和项目细节都塞进长期记忆，只会让真正有用的信息被过时、无关的内容淹没。没有选择的记忆不是上下文，而是噪声。

Keepygaga 只保存少量、能跨任务长期发挥作用的信息：用户是谁、希望 Agent 怎样工作，以及少数持续关注的主题、项目、责任或人物关系。临时状态留在当前对话或它的直接真源里，例如日历、任务管理器、项目文档、Issue 或 Git 历史。只有经过明确判断、确认能跨任务长期发挥作用的事实，才进入核心记忆。

这套经过筛选的核心记忆属于用户，并随用户在 Codex、Claude Code、WorkBuddy、Grok、Hermes 与 Antigravity CLI 之间流动，而不是被困在各宿主的记忆孤岛中。唯一事实源是一个私有 Memory Root 中的可读 Markdown；推荐把它放进 Obsidian Vault，也兼容任意 Markdown 编辑器。

产品刻意分成三个界面：

- **Obsidian 或其他 Markdown 编辑器**供人查看、纠正和整理记忆。
- **各宿主全局规则里的托管块**下发 Agent Contract、Profile、Preferences 与 Memory Index；Agent 用原生文件工具直接读写 Memory Root。
- **`keepygaga` CLI** 负责安装和维护这条交付链：`sync`、`check`、`doctor`、宿主接线、状态、修复和卸载，不承担日常记忆浏览或编辑。

Keepygaga 不需要数据库、向量索引、MCP Server、Hook 或源码 checkout；Obsidian 是推荐的人类界面，不是运行依赖。

核心记忆由 `profile.md`、`preferences.md` 以及 `topics/`、`areas/` 的直属页面组成；用户认识的人统一写入 `topics/people.md`。每页 frontmatter 只有 `description` 与 `aliases`，正文每行一条 Fact：`- [stated|observed] content [YYYY-MM-DD]`。持续项目共用可选索引 `areas/projects.md`，每个项目一行：项目名、一句话简介、规范真源和整体阶段；版本、发布和近期进展现查，不进记忆。

`keepygaga sync` 渲染一个托管块，写入每个已登记宿主的全局规则文件，只替换块内内容。块内依次为 Agent Contract、Profile、Preferences，以及 Memory Index：先给出 Memory Root 绝对路径并标明是数据，再按分区每页一行 `path — description (aliases)`。任务命中索引条目时 Agent 才读取该页。macOS 上由用户级 LaunchAgent 在 Memory Root 变化时运行 `sync`，并每五分钟兜底一次以覆盖原地改写；其他平台在编辑后手动运行 `keepygaga sync`。

块体积不超过 8 KB（UTF-8，`[memory.limits] block_bytes`）。超限时 `sync` 先去掉索引 aliases，再去掉 description；仍放不下就保留上一次合规的块，并加一行提示，写明该精简哪一页、超了多少字节。`keepygaga check` 只读报告格式问题；格式错误只报告不阻止，单页出错不影响其他页的渲染。

宿主原生记忆可以继续负责该宿主的会话召回与项目内学习。Keepygaga 只保存关于用户本人、跨项目跨 Agent 都成立的稳定事实；偏好只包括称呼、语言、语气和回复格式。宿主全局规则保存工作方式、边界和产出标准（共有部分在各宿主之间同步）以及安全与授权红线。项目文档保存项目命令、术语与决策。

## 安装

要求 Python 3.12+ 和 [`uv`](https://docs.astral.sh/uv/)。

### Agent 引导安装（推荐）

把下面一句话交给当前正在使用的 Agent：

> 请从 https://github.com/TimWongUp/keepygaga 的最新官方 Release 为当前 Agent 快速安装或更新 Keepygaga：自动判断首次安装、版本更新、仅修复当前宿主或无需操作，复用现有配置和记忆；只在首次初始化、发现冲突或可能覆盖数据时询问我，完成后报告结果和重启要求。

[Agent Fast Install To-do](docs/agent-install.md) 是这条路径的权威流程。它在下载前检查已安装版本，只执行当前生命周期分支和当前 Agent，并复用已有数据。较重的 [Home Page 来源迁移](docs/source-migration.md) 只在首次初始化或发现具体重复时加载。宿主原生记忆保持不变；用户需要时，Agent 再提供当前官方宿主文档供用户自行配置。

### 手动安装

从同一个[最新 GitHub Release](https://github.com/TimWongUp/keepygaga/releases/latest)把 `keepygaga-X.Y.Z-py3-none-any.whl` 与 `SHA256SUMS` 下载到私有、非符号链接路径。安装前立即核对将要执行的那个 wheel 的 SHA-256，并用同一个绝对路径执行；将下方的 `X.Y.Z` 替换为该版本号：

```shell
uv tool install /absolute/private/path/keepygaga-X.Y.Z-py3-none-any.whl
uv tool update-shell
```

重开终端使工具目录进入 `PATH`，然后运行 `keepygaga install`。

校验和只能发现文件损坏或资产不匹配；它不是签名、来源证明、独立发布者认证，也不验证从包索引解析的依赖。

交互安装会先让用户确认或输入 Memory Root，再检测可用宿主并由用户选择。已有 `agents-memory` 记忆树可以直接接入；配置完成后，后续新增 Agent 会自动复用该目录。`--yes` 在 TTY 中也不询问输入，复用已配置的 Memory Root 或平台默认目录，并要求显式列出全部目标：

```shell
keepygaga install --yes --host codex --host claude-code
```

当前适配 Codex、Claude Code、WorkBuddy、Grok、Hermes 与 Antigravity CLI。对每个选中宿主，`install` 写入托管块；在已核实配置项的宿主上授予 Memory Root 写权限（Codex 为 `sandbox_workspace_write.writable_roots`，Claude Code 为 `permissions.additionalDirectories`）；并清除旧版本留下的 `keepygaga` MCP 注册和 Keepygaga 自有 Hook。其他配置保持不变。

默认配置与记忆目录使用各平台原生路径。非交互首次安装如需复用已有私有记忆树，可传入 `--memory-root`；不要把记忆树放进公开或自动发布目录。

新安装会写入块体积上限及默认值；已有配置文件不会被改写，旧版 Store 容量字段可读但不再生效：

```toml
[memory.limits]
# sync 写入全局规则的托管块最大 UTF-8 字节数。
block_bytes = 8192
```

## 运维

```shell
keepygaga sync
keepygaga check
keepygaga doctor --json
keepygaga status
keepygaga status --latest-version vX.Y.Z --host codex
keepygaga repair --yes
keepygaga uninstall --yes
```

`sync` 只在块内容变化时写文件；`check` 只读；`doctor` 另外检查配置、块体积、宿主块是否过期和后台监视器。`status` 只把安装状态文件当作发现线索；传入最新官方版本标签和当前宿主后，它会只读返回 `update`、`initialize`、`activate`、`repair`、`no_op` 或 `manual_review`；找不到 launcher 则属于独立的首次安装分支。`repair` 重新对齐已记录宿主；`uninstall` 移除托管块和旧版 MCP、Hook 注册，卸载最后一个已登记宿主时同时移除 LaunchAgent；配置、记忆树和已授予的目录权限保留。

只更新当前宿主时，下载新版 wheel 与同一 Release 的 `SHA256SUMS`，在安装前立即重新校验将要执行的绝对路径，把该命令的 `UV_TOOL_DIR` 设为规划版 `status` 返回的 `lifecycle.tool_root`，再运行 `uv tool install --force /absolute/private/path/keepygaga-X.Y.Z-py3-none-any.whl`，最后执行 `keepygaga install --yes --host HOST`。本版本没有 Hook 命令，因此 `install` 会同时从其他已记录宿主中删除 Keepygaga 自有的 Hook 命令（`sibling_hooks`），并同步所有已登记宿主的托管块。整体对齐仍落后的宿主列为 `stale_hosts`；运行 `keepygaga repair --yes` 对齐它们。

`keepygaga upgrade` 返回 `manual_review`，不修改运行时或宿主：`uv tool upgrade` 无法发现更新的版本化 Release wheel。安装来源与包管理器分别判断；本地下载的归档不会保留官方下载 URL，因此替换运行时前需要独立核实原安装来源。同版本下仍可初始化或对齐宿主，无需替换运行时。

Claude Code 生命周期命令遵循 `CLAUDE_CONFIG_DIR`；安装、状态检查、修复和卸载时应保持该环境变量一致。

高级确定性入口仍为 `keepygaga host setup|uninstall HOST`。

## 集成结构

- 所有接入宿主都会在会话开始和压缩后读取自己的全局规则文件，所以托管块无需 MCP 或 Hook 就能到达每个会话，包括子代理。
- 会话中对记忆的修改从下一个会话起可见。
- Memory Index 作为数据出现在全局规则里：条目保持为简短路由标签；加载全局规则的子代理能看到整份索引，包括 `topics/people.md`。
- 应用、Agent Contract、安装状态和记忆 schema 分别演进版本。

配置级测试只证明投影、保留、幂等与失败边界；只有真实客户端加载了托管块，才能称为现场验证。

## 开发验证

```shell
uv sync
uv run pytest -q
uv run ruff check .
uv run pyright
uv run python scripts/smoke_sync.py
uv build
uv run python scripts/check_distribution.py dist/*
```

Sibling 项目 `keepygaga-knowledge` 与本项目完全独立，不进入 Keepygaga 包，也不被运行时 import。参见 [架构](docs/architecture.md)、[运维](docs/operations.md) 与 [贡献指南](CONTRIBUTING.md)。

## 致谢

Keepygaga 的核心记忆设计受到 Claude Code 记忆系统的启发。

也感谢 Claude Code 团队在 AI 记忆领域的开创性工作。

## 安全与许可证

记忆文件是可信本地输入，可能含个人信息。请保持 Memory Root 私密，并在提交到任何仓库前检查内容。安全问题请使用 [GitHub 私密漏洞报告](https://github.com/TimWongUp/keepygaga/security/advisories/new)。

MIT License，见 [LICENSE](LICENSE)。
