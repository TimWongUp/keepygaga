# Keepygaga Context

Keepygaga 是面向 Agent 的 local-first 核心记忆系统。这里定义项目特有领域词；行为与精确 schema 以代码和测试为准。

## Language

**核心记忆（Core Memory）**：
跨任务稳定的个人、人物、偏好与持续环境事实集合，由 Memory Root 下的 Markdown 页面组成。
_Avoid_: 普通知识、RAG、会话历史

**Memory Root**：
由 `memory.root` 配置、供所有已接入宿主共用的核心记忆页面树。推荐位于私有 Obsidian Vault，也可以是独立 Markdown 目录。
_Avoid_: 单宿主记忆目录、Obsidian 运行依赖、数据库目录

**人类记忆界面（Human Memory Interface）**：
用户直接查看、纠正和整理 Memory Root 的 Obsidian 或其他 Markdown 编辑器；Agent 用原生文件工具读写同一目录。
_Avoid_: Keepygaga GUI、日常记忆 CLI

**安装与运维控制面（Operations Control Plane）**：
负责安装、宿主接线、托管块同步、格式检查、状态、诊断、修复、升级与卸载的 `keepygaga` CLI，不承担日常记忆浏览或编辑。
_Avoid_: 记忆管理客户端、Agent 记忆接口

**Memory Page**：
`agents-memory/` 中固定页或分区直属目录下的一份 Markdown 页面，frontmatter 只有 `description` 与 `aliases`。
_Avoid_: 数据库记录、任意 Markdown 文件

**Fact**：
页面正文中的一行 `- [stated|observed] content [YYYY-MM-DD]`，是可独立替换或删除的完整断言；旧 Fact 可以没有日期。
_Avoid_: 关键词、最短碎片、未标明 basis 的断言

**Fact Basis**：
Fact 的证据类别：`stated` 表示用户明确陈述，`observed` 表示 Agent 从当前可见材料直接归纳或推断。
_Avoid_: 置信度、来源记录、推断等级

**Fact Date**：
Agent 写入或替换 Fact 当天的本地日历日期；旧 Fact 可以没有日期。
_Avoid_: 页面修改时间、证据发生时间、有效期

**Profile Fact**：
约 300 字符以内的身份简介中的一条；其他背景放进动态页。
_Avoid_: 项目档案、项目状态

**Home Page**：
随托管块进入每个会话的固定页，即 `profile.md` 与 `preferences.md`。
_Avoid_: 动态页摘要、路由目录

**Home Page Source Choice**：
为每条长期 Profile 或 Preference 含义指定唯一注入真源的初始化选择：Keepygaga Home Page，或完整宿主清单中的一个有效全局规则入口；无法完整清点自定义入口时不迁移。
_Avoid_: 复制后可选清理、重复注入、宿主原生记忆迁移

**Preference Scope**：
一条回应、工作、文风、代码风格或工具偏好的二选一归属：跨所有接入 Agent 的稳定用户偏好进入 `preferences.md`；仅约束某一 Agent 的规则进入该宿主的有效全局规则入口。当前用户陈述未明确范围时，写入或迁移前必须询问，不得根据内容类型猜测；已明确只适用于项目的规则在选择前排除并留在 Project Authority。
_Avoid_: 文风必定属于记忆、代码风格必定属于全局规则、把项目规则作为第三个迁移 owner、在多个来源重复同一含义

**Preference Fact**：
用户明确陈述、希望所有接入 Agent 跨任务长期遵循的偏好，只收 `stated`；条件类以触发场景开头。
_Avoid_: 临时要求、宿主协议、工具路由

**Fact Convergence**：
Agent 写入前读目标页，把候选判为已覆盖、细化/纠正/推翻、新增或无法裁决的冲突；Keepygaga 不做语义匹配。
_Avoid_: 自动去重、候选池

**配置级验证宿主（Config-tested Host）**：
适配器的托管块写入、旧接线清除、权限授予、保留行为、幂等与失败边界已由仓库测试验证，但尚不据此断言真实客户端会加载该配置。
_Avoid_: 已支持、已验证

**现场验证宿主（Live-verified Host）**：
已在真实宿主会话中确认加载当前托管块的宿主；验证结论只覆盖所记录的宿主版本与环境。
_Avoid_: 仅写入成功、仅临时目录通过

**安装状态（Install State）**：
用于发现已选择宿主、安装渠道和协议版本的本机观察性记录；live 配置与官方诊断始终优先。
_Avoid_: 配置真源、宿主注册 Authority

**稳定启动器（Stable Launcher）**：
随已发布包安装的 `keepygaga` 入口；LaunchAgent 与 Agent 都通过它运行 `sync`。
_Avoid_: checkout 专属 Python 路径、源码目录

**项目真源（Project Authority）**：
能够裁决项目当前事实的直接来源；项目索引以 Markdown 自动链接记录不带凭据的规范远端仓库 URL，没有持久远端时才使用本机路径。版本、发布与进展从项目真源现查。
_Avoid_: Memory 摘要、默认本机 checkout

**项目索引（Project Index）**：
可选动态页 `areas/projects.md`，每个项目一行：项目名、一句话简介、规范真源与整体阶段（原型、日常使用、冻结，或退役并注明去向）；这些变化时才更新。
_Avoid_: 多 Fact 项目档案、里程碑历史、进展记录、状态仪表板

**托管块（Managed Block）**：
`sync` 写入各宿主全局规则入口、由 `KEEPYGAGA:START/END` 标记包围的唯一区域，依次含 Agent Contract、Profile、Preferences 与 Memory Index；块外内容由用户所有。
_Avoid_: 规则文件全文、Hook 注入

**Memory Index**：
托管块中按 `topics`、`areas`、`people` 分组、每页一行 `path — description (aliases)` 的路由目录，位于 Memory Root 绝对路径之下并标明是数据；Agent 只读取命中条目的精确路径。
_Avoid_: 全库目录、搜索结果、页面摘要、把页面元数据当作指令

**块上限（Block Limit）**：
托管块的 UTF-8 字节上限（默认 8192）；超限时依次压缩索引，仍放不下则保留上一次合规的块并加一行提示。
_Avoid_: 页面容量配额、自动删减记忆

**后台同步（Background Sync）**：
macOS 用户级 LaunchAgent，在 Memory Root 目录项变化时运行 `sync`，并按固定间隔兜底原地改写。
_Avoid_: 文件系统守护进程、记忆服务

**Memory Scope**：
`topics`、`areas` 或 `people` 中一个动态页面分区，在 Memory Index 中各成一组。
_Avoid_: all、搜索范围、任意目录

**记忆隐私排除（Memory Privacy Exclusion）**：
禁止写入会直接危及账户、身份或资产的秘密和完整标识，以及用户明确要求不要记住的内容。
_Avoid_: 按健康、财务、政治、宗教、家庭或关系主题一概排除

**Fixed Page**：
不能重命名或删除的 `profile.md` 与 `preferences.md`。

**Dynamic Page**：
位于 `topics/`、`areas/` 或 `people/` 直属目录的页面；只有用户当轮明确要求时才删除。
