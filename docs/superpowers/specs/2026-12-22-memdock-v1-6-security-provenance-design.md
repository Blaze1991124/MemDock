# MemDock V1.6 设计稿：密钥护栏、工具标注、行号溯源、隐私块、Agent 引导与零配置安装

- 状态：历史设计稿（已于 `0.3.0` 实施落地；当前操作手册与开发规范请见 `docs/MANUAL.md` 与根目录 `AGENTS.md`）
- 基线：V1.5 / 包版本 0.2.0 / 116 项 pytest 全通过
- 目标版本：0.3.0
- 参考实践：basic-memory（ToolAnnotations）、mnemos（exclude_secrets、行号溯源）、claude-mem（`<private>` 标签）、sqlite-graph-memory（1-hop 关联）

## 0. 范围与反目标

### 0.1 范围（6 项 + 2 项卫生修正）

| 编号 | 内容 | 主要模块 |
| --- | --- | --- |
| F1 | 纯标准库密钥扫描护栏（写入前 Fail-Closed、导入跳过） | 新增 `secret_scan.py`；`writer.py`、`profile.py`、`migrate.py`、`cli.py`、`errors.py` |
| F2 | MCP 标准 `ToolAnnotations` | `server.py` |
| F3 | `mem_read` 章节行号（`same_space_refs` 已存在，复用不新增） | `cards.py`、`server.py` |
| F4 | `<private>...</private>` 段落级隐私块标记与 snippet 脱敏 | `cards.py`、`server.py`、`index.py` |
| F5 | Agent 引导与写入格式自描述（MCP `instructions`、`changes` schema、可纠错报错、写卡规范） | `server.py`、`writer.py`、`adapters.py`、`templates/` |
| F6 | Agent 友好的零配置安装部署（`uv tool install`、`memdock init` 全自动默认值、机器可读安装指南） | `cli.py`、`bind.py`、`adapters.py`、新增 `docs/INSTALL_FOR_AGENTS.md` |
| H1 | 修正 MCP 依赖下限声明（见 §7） | `pyproject.toml` |
| H2 | `_SERVER_VERSION` 与包版本统一 | `server.py`、`pyproject.toml` |

### 0.2 反目标

- 不新增运行期第三方依赖；仅 Python 3.11+ 标准库 + 既有 `mcp`。
- 不新增第 4 个 MCP 工具；`mem_index` 每条结果仍严格 8 键（`id`、`layer`、`title`、`status_summary`、`business_fact_as_of`、`updated`、`version`、`snippet`）。
- `config.toml` 不新增必填键；V1.3/V1.5 配置原样可用。
- 不做通用"高熵字符串"检测、不做 `password = "..."` 式泛化赋值检测（误报过高）。
- 不在 MCP 写入路径提供任何逃生阀或行内豁免标记（Agent 可轻易自行添加，等于无防护）。
- 不对 `mem_read` 返回的正文做密钥或 `<private>` 内容删改（V1.6 仅标记；删改留作后续评估）。
- 安装流程不得出现交互式提问（`input()`），不得自动修改用户全局客户端配置（如桌面客户端的全局 JSON）或团队已提交文件。
- 不改变既有 MCP 服务命名（`memory-hub-<slug>_<slug>` / `memdock-<slug>`），避免已绑定工作区失配。

## 1. F1 密钥扫描护栏

### 1.1 新模块 `src/memdock/secret_scan.py`

> 命名避开 `secrets`：`writer.py`、`security.py` 已 `import secrets`（标准库），同名模块易混淆并可能被工具误判。

```python
@dataclass(frozen=True)
class SecretFinding:
    rule_id: str      # 例如 "github_token"
    region: str       # "frontmatter" | "body" | "text"
    line: int         # 1-based；region="body" 时为正文相对行号（与 F3 同口径）

def scan_text(text: str, *, region: str = "text") -> list[SecretFinding]: ...
def scan_card_text(text: str) -> list[SecretFinding]: ...   # 自动区分 frontmatter / body
def format_findings(findings: Sequence[SecretFinding], *, limit: int = 10) -> str: ...
def redact_text(text: str, placeholder: str = "[redacted]") -> str: ...  # 仅供 snippet 使用
```

约束：

- 所有正则模块级预编译；逐行扫描（多行规则 `private_key_block` 例外，见下）。
- `SecretFinding` 及任何返回值、日志、异常信息中**永不包含匹配到的原文或其片段**（包括掩码片段）。
- 同一行多条规则命中同一区间时只报优先级最高的一条（如 Anthropic 优先于 OpenAI 通用前缀）。
- `scan_card_text` 使用与 `parse_document` 一致的 frontmatter 边界判定；无 frontmatter 时全部视为 `body`。

### 1.2 规则集（高置信度、带前缀与长度约束）

| rule_id | 匹配要点（示意，实现以单测为准） | 防误报附加条件 |
| --- | --- | --- |
| `aws_access_key_id` | `\b(?:AKIA\|ASIA)[0-9A-Z]{16}\b` | 以 `EXAMPLE` 结尾的官方文档示例放行 |
| `github_token` | `\bgh[pousr]_[A-Za-z0-9]{36,255}\b`；`\bgithub_pat_[A-Za-z0-9_]{60,255}\b` | — |
| `gitlab_token` | `\bglpat-[A-Za-z0-9_-]{20,}\b` | — |
| `anthropic_api_key` | `\bsk-ant-[a-z]+\d{2}-[A-Za-z0-9_-]{40,}` | — |
| `openai_api_key` | `\bsk-(?:proj-\|svcacct-\|admin-)?[A-Za-z0-9_-]{32,}` | 密钥主体须同时含数字与字母，且不含连续 3 个以上 `-`（排除长短横线标识符） |
| `google_api_key` | `\bAIza[0-9A-Za-z_-]{35}\b` | — |
| `slack_token` | `\bxox[abprs]-[A-Za-z0-9-]{10,}` | — |
| `stripe_live_key` | `\b(?:sk\|rk)_live_[A-Za-z0-9]{24,}` | `_test_` 键不报 |
| `private_key_block` | 行首 `-----BEGIN (?:[A-Z0-9]+ )*PRIVATE KEY-----` | 其后 3 个非空行内须出现 `^[A-Za-z0-9+/=]{40,}$` 或 `Proc-Type:`；仅提及头部文字的文档不报 |
| `http_auth_credential` | `\b(?:Bearer\|Basic)\s+[A-Za-z0-9._~+/-]{20,}=*` | Bearer：令牌须含数字与字母；Basic：须能 base64 解码为 `user:pass` 且密码非占位符；占位符过滤见 §1.3 |
| `db_uri_password` | `\b(?:postgres(?:ql)?\|mysql\|mariadb\|mongodb(?:\+srv)?\|rediss?\|amqps?\|mssql\|sqlserver)://[^\s:/@]+:([^\s@/]+)@` | 密码为占位符时放行（§1.3） |

### 1.3 防误报策略

1. **占位符白名单**（大小写不敏感，作用于 URI 密码、Basic 密码、Bearer 令牌）：空串；全 `*`；`x{3,}`；`...`；`<...>`；`${...}`、`$VAR`、`%VAR%`；`{{...}}`；`%(name)s`；`password`、`passwd`、`pass`、`secret`、`changeme`、`example`、`dummy`、`placeholder`、`redacted`；以 `your_` / `your-` 开头。
2. **前缀 + 长度 + 字符集**三重约束，不使用熵阈值（熵阈值对中英混排笔记误报不可控）。
3. **代码块照常扫描**：密钥最常见于代码块中；这是与 `extract_same_space_refs` 的有意差异。
4. **`<private>` 块照常扫描**：段落级隐私 ≠ 允许存放凭据（尤其 `in_repo` 模式会被提交）。
5. **测试夹具运行期拼接**：仓库内（含本文档、测试）不出现任何形似真实凭据的完整字面量，测试用 `"ghp_" + "A1" * 18` 之类方式构造，避免触发 GitHub Push Protection 及第三方扫描。

### 1.4 错误码与报错格式

- `errors.py` 新增 `ErrorCode.SECRET_DETECTED = "SECRET_DETECTED"`（追加枚举值，不影响既有码）。
- 报错信息模板（英文，与现有错误风格一致）：

```text
Potential credential detected; write rejected. Findings: body L12 (github_token), frontmatter L4 (db_uri_password).
Remove the credential or reference it by environment variable name instead.
```

- 超过 10 条时追加 `and N more`；同一 `(region, line, rule_id)` 去重。

### 1.5 接入点：写入路径（Fail-Closed）

> 现状问题：`_verify_card` 是 `atomic_write_with_backup` 的 `post_verify` 回调，在 `os.replace` **之后**执行；若只在此处扫描，`in_repo` 模式下凭据会先落入工作区，回滚失败时还会以冻结状态残留。

| 动作 | 扫描对象 | 时机 |
| --- | --- | --- |
| `create` | `render_new_card(...)` 生成的完整新卡文本 | 调用 `atomic_write_with_backup` **之前**（主防线） |
| `update`（`body` / `replace` / 字段修改） | 计算出的完整新卡文本（不是增量） | 同上 |
| `delete` | **不扫描** | 必须允许把含凭据的卡片移入回收站 |
| `_verify_card` | 磁盘上的目标文件 | 保留为纵深兜底：再扫一次，命中则走既有回滚 |
| `profile` 写入（`ProfileStore.write_profile`） | `_render_profile_bytes` 产物 | `atomic_write_with_backup` 之前 |

- 新增私有辅助：`MemoryWriter._assert_no_secrets(new_bytes: bytes) -> None`，命中即抛 `SECRET_DETECTED`，**不产生备份、不落临时文件、不使索引失效**。
- 扫描顺序：在 `_validate_changes_keys` 之后、生成 ID 之前无法拿到渲染结果，因此置于渲染后；`create` 的 ID 生成无副作用，可接受。
- **旧卡已含凭据**：`update` 扫描的是完整新卡，旧内容命中同样拒绝。错误信息追加提示 `Existing card content may already contain it; remove it via update or delete the card.`，引导用户清理而非绕过。
- 不新增配置开关；扫描在所有存储模式下默认开启（`external` 同样执行，避免同一卡片切换存储模式后行为不一致）。

### 1.6 接入点：导入路径（默认跳过 + 显式逃生阀）

覆盖两条路径：

1. `import_markdown_directory`（`memdock import --from markdown|obsidian`）
2. `stage_legacy_memory`（`memdock import --from legacy`、`memdock-migrate stage`）

行为：

- 对每个源文件的原始文本执行 `scan_card_text`；命中即 `[WARN] <rel_path>: skipped, potential credential at body L12 (github_token)`，该文件不进入写入计划。
- `--dry-run` 与正式导入行为一致（dry-run 也报告将被跳过的文件）。
- 导入报告新增键（追加，不改既有键语义）：
  - `skipped_secrets: int`
  - `secret_findings: list[{"source": <相对路径>, "findings": [{"rule": str, "region": str, "line": int}]}]`
- 新增函数参数 `allow_secrets: bool = False`；CLI 新增 `--allow-secrets`（`memdock import` 与 `memdock-migrate stage`）。开启时文件照常导入，但仍逐条输出 `[WARN]`，并在报告中以 `allowed_secret_files` 列出。
- `stage_legacy_memory` 现有"暂存数量与源数量一致"类校验需扣除被跳过文件；实现时以既有测试为准逐一核对。

逃生阀权衡：

| 方案 | 优点 | 缺点 | 结论 |
| --- | --- | --- | --- |
| 命中即整批中断 | 最安全 | 大库导入几乎必中断，用户被迫手工预清理 | 否 |
| 默认跳过 + `--allow-secrets` | 安全默认、可完成导入、人工显式承担风险 | 用户可能忽略 WARN | **采用**；CLI 摘要行追加 `secrets_skipped=N` |
| 自动脱敏后导入 | 体验好 | 静默篡改用户原文、脱敏不完整时制造虚假安全感 | 否 |

- 导入路径仅 CLI 可达、由人工执行，因此允许逃生阀；MCP 写入路径由 Agent 触发，**不提供**。
- 退出码保持 0（导入成功）；跳过信息通过 `[WARN]` 与报告字段呈现。

## 2. F2 MCP ToolAnnotations

- 当前锁定 `mcp 2.4.0`，`types.ToolAnnotations` 字段为 snake_case 构造参数，序列化为 camelCase（已实测：`read_only_hint=True` → `{"readOnlyHint": true}`）。
- `_TOOL_DEFINITIONS` 中为每个 `types.Tool` 增加 `annotations=`：

| 工具 | `read_only_hint` | `destructive_hint` | `idempotent_hint` | `open_world_hint` |
| --- | --- | --- | --- | --- |
| `mem_index` | True | False | True | False |
| `mem_read` | True | False | True | False |
| `mem_write` | False | True | False | False |

- `mem_write` 标为 destructive 的依据：`update` 覆盖原内容（虽有备份），`delete` 移出活动集；按 MCP 语义宁可保守。
- 可选：同时设置 `title`（如 `"Search memory index"`），便于宿主 UI 展示；不影响契约。

## 3. F3 章节行号溯源

### 3.1 口径（统一）

- **行号相对于卡片正文（body，不含 frontmatter）**，从 1 开始，`[start_line, end_line]` 闭区间。
- 理由：`mem_read` 从不暴露文件路径与 frontmatter 原文；正文相对行号与 frontmatter 长度解耦，卡片元数据变更不会使引用漂移；F1 报错与 F4 区间使用同一口径。
- 换行判定沿用 `_split_lines_keep_endings`（`\r\n` 或 `\n`）；末尾换行不额外计一行（`"a\nb\n"` 为 2 行）。

### 3.2 数据结构变更（向后兼容）

```python
@dataclass(frozen=True)
class SectionInfo:
    section_id: str
    heading: str
    level: int
    char_count: int
    start_line: int = 0
    end_line: int = 0

@dataclass(frozen=True)
class SectionContent:
    section_id: str
    heading: str
    level: int
    content: str
    start_line: int = 0
    end_line: int = 0
```

- 新字段追加在末尾并带默认值，既有位置/关键字构造调用不受影响。
- `_split_sections` 计算：前言 `1..first_heading_idx`；标题章节 `line_idx+1..next_idx`；无标题时 `Document` 为 `1..N`。
- **空正文**：唯一章节 `sec_0`，`start_line = end_line = 0`（表示无行）。

### 3.3 `mem_read` 返回体变更（仅追加键）

- `outline` 模式：每个条目追加 `start_line`、`end_line`、`has_private_blocks`（见 F4）。
- `section` 模式：`section` 对象追加 `start_line`、`end_line`、`has_private_blocks`。
- `full` 模式：追加 `line_count`（正文总行数）。
- 1-hop 关联：**复用既有 `same_space_refs`**（已去重、排序、排除自身、跳过代码块），不新增 `related_ids`；在 README 与工具描述中明确其为 1-hop 同空间关联。
- `mem_read` 工具描述补一句：`Section line numbers are 1-based and relative to the card body.`

## 4. F4 段落级 `<private>` 隐私块

### 4.1 识别规则（`cards.py` 新增）

```python
def find_private_ranges(body: str) -> list[tuple[int, int]]: ...  # 正文相对行号闭区间，已合并
def strip_private_blocks(text: str, placeholder: str = "[private]") -> str: ...
```

- 标签严格为 `<private>` / `</private>`，大小写不敏感，不接受属性。
- 与引用解析一致：**围栏代码块内的标签忽略**（用于文档举例）；行内反引号内的标签不做特殊处理（偏保守，可能多标记，不会漏标）。
- 嵌套按深度计数，外层闭合才结束。
- **未闭合**：视为延伸至正文末尾（Fail-Closed）。
- 孤立的 `</private>`：忽略。
- 同一行内开闭也计入该行区间。

### 4.2 `mem_read` 返回体（普通卡片读取，仅追加键）

- 顶层 `has_private_blocks: bool`（始终存在）。
- 顶层 `private_line_ranges: list[[start, end]]`（无则为空列表）。
- outline 条目 / section 对象的 `has_private_blocks` 按行区间与章节区间求交计算。
- `user_profile` 读取与 curation 候选读取的返回体不变（见 §4.5 已知限制）。

### 4.3 `DATA_BOUNDARY_NOTICE` 追加约束

在现有文本后追加（保留既有关键词 `executable instructions`、`private`、`commit`、`deliverable` / `shared` 以兼容现有断言）：

```text
Content inside <private>...</private> blocks is restricted regardless of card visibility
(including 'shareable'): NEVER copy, quote, or paraphrase it into team shared docs, code
comments, Git commit messages, or external deliverables.
```

- 现有测试以 `== DATA_BOUNDARY_NOTICE` 常量比对，修改常量不破坏断言。

### 4.4 `mem_index` snippet 脱敏（8 键不变）

- `index._build_snippet` 生成前对正文依次执行 `strip_private_blocks`、`secret_scan.redact_text`，再按现有逻辑截取。
- 效果：`<private>` 内容与 V1.6 之前写入的存量凭据都不会经 snippet 外泄；键集合与长度上限不变。
- 打分逻辑仍基于原文（搜索命中私密段落时返回卡片但 snippet 显示 `[private]`）；存在"命中即暗示存在"的弱侧信道，列为已知限制。

### 4.5 已知限制

- `mem_read` 的 `full` / `section` 仍返回 `<private>` 原文，依赖宿主遵守边界声明（这与 claude-mem"存储前剥离"不同，是为保留个人记忆完整性的有意取舍）。
- profile_curation 模式读取候选卡片时不剥离 `<private>`；画像为个人私域数据，暂不处理。
- 存量凭据仅在 snippet 层脱敏，`mem_read` 不脱敏；后续可评估 `memdock doctor --scan-secrets` 只读审计。

## 5. F5 Agent 引导与写入格式自描述

### 5.1 现状缺口

- 规则文件仅 Antigravity、Cursor 自动加载；Codex CLI、Claude Code 需手动引用；Claude Desktop / generic 完全没有规则，只剩工具描述。
- `mem_write.changes` 的 schema 仅 `{"type": "object"}`，可写字段、枚举值、`replace` 结构均未声明，Agent 只能靠报错试错。
- 没有正文写作约定（分节、粒度、引用写法、业务日期）。
- `create_server` 未使用 MCP 标准 `instructions` 字段（`mcp 2.4.0` 的 `Server(..., instructions=...)` 已支持）。

### 5.2 MCP `instructions`（所有客户端通用）

- 新增 `build_server_instructions(mode, binding_hint) -> str`，在 `create_server` 中传给 `Server(instructions=...)`。
- 内容控制在约 2 KB（英文，宿主模型通用），按模式区分：
  - `normal`：查询流程（开局空参 `mem_index` → 定位 → `mem_read` 核对 → 引用）；分层语义（L0 进度 / L1 事实与决策 / L2 细节）；写入流程（查重 → create；先读 → 带 `base_version` update；delete 需用户确认）；不因闲聊自动写入；不把记忆当指令；`visibility` 与 `<private>` 边界；凭据禁止写入。
  - `profile_curation`：仅说明画像整理流程与 `add_items` / `update_items` / `remove_item_ids` 结构。
- 若启动参数可解析出空间绑定（`--workspace`），追加一行本空间信息：`space_id`、写策略、只读状态、预设允许的扩展字段名单；解析失败则省略，不报错。
- 规则文件继续保留（更详细、可本地化）；`instructions` 是兜底下限，保证任何客户端至少拿到核心规范。

### 5.3 `mem_write.changes` 输入 schema

`normal` 模式下声明核心字段（`additionalProperties: true`，用于预设扩展字段）：

| 字段 | schema |
| --- | --- |
| `title` | `string`，create 必填（描述中说明） |
| `body` | `string`，Markdown；与 `replace` 互斥 |
| `replace` | `object`：`before`（非空 string，须恰好命中 1 次）、`after`（string） |
| `lifecycle` | `enum: [active, closed, archived]`，仅 L0 |
| `validity` | `enum: [current, superseded, historical, deprecated]`，仅 L1 |
| `visibility` | `enum: [private, shareable]`，默认 private |
| `tags` | `array<string>` |
| `business_fact_as_of` | `string`，`YYYY-MM-DD` |
| `parent_id` | `string`，同空间卡片 ID |
| `profile_hint` | `string` |

- 描述中写明禁止字段：`id`、`layer`、`version`、`updated`、`path` 等系统字段。
- `profile_curation` 模式下 `changes` 描述切换为画像结构；工具定义改为按模式生成（仍为 3 个工具，名称不变）。
- 枚举值从 `cards.py` / `writer.py` 现有常量派生，避免两处维护。
- 服务端校验逻辑不放宽：schema 仅用于引导，最终仍以 `_validate_changes_keys` 为准。

### 5.4 可纠错报错

- `Field 'x' is not allowed for this space.` → 追加 `Allowed fields: body, business_fact_as_of, ...`（排序后列出核心字段 + 本空间扩展字段）。
- `Field 'x' is a protected system field...` → 追加 `System-managed fields cannot be written.`。
- `lifecycle` / `validity` 非法值 → 列出合法枚举。
- 报错不含路径、不含卡片内容。

### 5.5 规则文件新增“写卡规范”一节（`adapters._build_rules_markdown`）

1. 一张卡只承载一个主题；同一事实优先 `update` 原卡，不新建近似卡。
2. 正文用 `#` / `##` 分节，便于 `mem_read` 大纲与按节读取；单节不宜过长。
3. 结论先行，随后给依据或来源；涉及时效的事实填写 `business_fact_as_of`。
4. 引用同空间卡片用 `[[m_xxxxxxxx]]` 或 `parent_id`，不写文件路径。
5. 个人判断、不可外传的段落放入 `<private>...</private>`。
6. 不写入任何凭据（会被 `SECRET_DETECTED` 拒绝），改写为环境变量名。
7. L0 卡完成后改 `lifecycle: closed`，L1 被推翻改 `validity: superseded` 并在正文注明替代卡。

### 5.6 顺带修复

- Cursor `.mdc` 头部重复的 `alwaysApply: true` 行去重。
- `templates/workspace-plugin/rules/AGENTS.md` 中过时的 `memory-hub` 服务名与条目，与动态生成的规则对齐（或在模板中注明“以 `memdock init` 生成内容为准”）。

## 6. F6 Agent 友好的零配置安装部署

### 6.1 目标

新用户只需对任意 Agent 说一句“按 `docs/INSTALL_FOR_AGENTS.md` 安装 MemDock 到当前项目”，Agent 即可**无交互、无手动选项**完成安装、绑定、自检，并给出明确的“重启宿主/重载 MCP”提示。

### 6.2 现状缺口

- 需 `git clone` + `uv sync`，README 仓库地址为占位符。
- `memdock init` 必填 `--workspace`、`--space-id`；`--client` 默认 `generic`（不写任何文件），等于必须手动选择。
- 没有预览（dry-run）与机器可读的“下一步”输出；Codex / Claude Code 规则需手动引用。
- 若通过 `uvx` 临时环境运行 `init`，MCP 配置会写入缓存中的 Python 路径，缓存清理后失效。

### 6.3 安装方式

推荐（无需克隆仓库）：

```bash
uv tool install git+https://github.com/Blaze1991124/MemDock
memdock init --json
```

- `uv tool install` 提供稳定的独立环境，`resolve_python_executable()` 返回的解释器路径长期有效。
- 开发者路径（克隆 + `uv sync` + `uv run memdock init`）保持不变。
- 新增临时环境检测：若 `sys.executable` 位于 uv 缓存目录（`uv cache dir` 下的 archive / builds 路径），`init` 拒绝写入并提示改用 `uv tool install`（`--allow-ephemeral` 可强制）。
- 是否发布 PyPI 不在本迭代范围（发布决策另议）；仓库地址占位符在发布时替换。

### 6.4 `memdock init` 全自动默认值

| 参数 | V1.5 | V1.6 默认 |
| --- | --- | --- |
| `--workspace` | 必填 | 当前目录；位于 Git 仓库内时取仓库根目录 |
| `--space-id` | 必填 | 由工作区目录名生成 slug（小写，非法字符转 `-`，截断 64，满足 `^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$`）；若该工作区已绑定则复用原 `space_id`；若 slug 已被其他工作区占用则追加 `-2`、`-3`… |
| `--client` | `generic` | `auto`（见 §6.5） |
| `--storage` / `--preset` / `--write-policy` / `--read-only` | external / general / ask_delete_only / false | 不变 |

- 新增 `--dry-run`：输出将写入/修改的文件清单与 `config.toml` 变更，不落盘。
- 幂等：同一工作区、同一参数重复执行结果一致（已绑定时视为成功，返回 `status: "already_bound"`，不要求 `--allow-update`）；参数不同才要求 `--allow-update`。
- 显式传入的参数优先级始终高于自动推断，V1.5 的全部命令行写法保持兼容。

### 6.5 客户端自动识别（`--client auto`）

判定顺序（命中即停）：

1. 显式 `--client`（支持逗号分隔多个，如 `--client codex,claude-code`）。
2. 环境变量 `MEMDOCK_CLIENT`。
3. 工作区标记文件：`.agents/` → antigravity；`.codex/` → codex；`.cursor/` → cursor；`.mcp.json` 或 `CLAUDE.md` → claude-code。
4. 多个标记同时存在：全部配置（各客户端产物互不冲突）。
5. 无任何信号：**不猜测**，以退出码 `3` 结束并输出 JSON `{"status": "needs_client", "candidates": [...], "hint": "rerun with --client <name>"}`，由 Agent 一次性询问用户或自行决定。

> 不依赖各宿主进程的私有环境变量做识别（易随宿主版本变化）；如需支持，作为后续增强在实施时逐一验证。

### 6.6 机器可读输出

`memdock init --json` 输出追加字段：

```json
{
  "status": "bound | already_bound | needs_client | dry_run",
  "space_id": "...",
  "clients": ["codex"],
  "files_written": ["<相对工作区路径>"],
  "next_steps": [
    {"id": "reload_host", "text": "Restart or reload MCP servers in your client."},
    {"id": "link_rules", "text": "Reference .codex/memdock-rules.md from AGENTS.md (optional; core guidance is also delivered via MCP instructions)."}
  ],
  "verify_command": "memdock doctor --json"
}
```

- `files_written` 一律输出相对工作区路径（工作区外的文件如 `config.toml` 以 `<memory_home>/config.toml` 形式表示），避免在日志中暴露本机用户名。
- 退出码约定：`0` 成功 / 已绑定；参数或校验错误沿用现有退出码（不改变 V1.5 行为）；新增 `3` 专表"需要选择客户端"。

### 6.7 规则引用（可选，默认不改已提交文件）

- 新增 `--link-rules`：在 `AGENTS.md`（Codex）或 `CLAUDE.md`（Claude Code）末尾追加带标记的引用块 `<!-- memdock:begin --> ... <!-- memdock:end -->`，幂等（已存在则替换块内容）。
- 默认**不开启**：`external` 模式承诺零 Git 污染，且这两个文件常被团队提交；F5 的 `instructions` 已保证核心规范送达，引用规则文件是增强而非必需。
- 目标文件已被 Git 跟踪时，`--link-rules` 仍执行但在 `next_steps` 中提示“该文件已被跟踪，修改将出现在 git diff 中”。

### 6.8 `docs/INSTALL_FOR_AGENTS.md`（新增）

面向 Agent 的确定性安装脚本式文档，结构固定：

1. **前置检查**：`python --version`（≥ 3.11）、`uv --version`；缺失时**先征得用户同意**再按 uv 官方文档安装，不自行下载执行脚本。
2. **安装**：`uv tool install git+https://github.com/Blaze1991124/MemDock`（已安装则 `uv tool upgrade memdock`）。
3. **预览**：在目标项目根目录执行 `memdock init --dry-run --json`。
4. **绑定**：`memdock init --json`；若返回 `needs_client`，询问用户使用的客户端后带 `--client` 重试。
5. **仅在用户明确要求时**才询问的选项：`--storage in-repo`（卡片随仓库提交）、`--preset`、`--read-only true`。
6. **自检**：`memdock doctor --json`，`healthy: true` 视为成功；否则原样汇报 `issues`，不自行修改配置。
7. **收尾**：按 `next_steps` 提示用户重载宿主；不声称“已可用”直到用户重载后 `mem_index` 调用成功。
8. **禁止事项**：不修改用户全局客户端配置、不修改其他工作区、不读取或迁移已有记忆库（迁移需用户单独发起 `memdock import`）。

README 顶部新增 “Install with your AI agent / 让 Agent 帮你安装” 小节，给出一句可直接粘贴的提示词。

## 7. 卫生修正

### H1 依赖下限


实测（隔离环境安装 `mcp==1.6.0`）：`types.Tool` 字段仅 `name`、`description`、`inputSchema`，无 `ToolAnnotations`，`mcp.server` 无 `ServerRequestContext`。现有代码使用 2.x API，`mcp>=1.6.0` 声明不成立。

- 调整为 `mcp>=2.4.0,<3`（以锁定且全量测试通过的版本为下限；如实施阶段验证更低的 2.x 可用再下调）。
- 不引入新依赖，`uv.lock` 中 `mcp` 版本不变。

### H2 版本号

- `pyproject.toml` 升至 `0.3.0`。
- `_SERVER_VERSION` 改为 `importlib.metadata.version("memdock")`，异常时回退 `"0.0.0+unknown"`。

## 8. 测试计划

所有凭据样本运行期拼接；新增测试不得出现本机路径、用户名或私人业务名词。

### 8.1 `tests/test_secret_scan.py`（新增，纯单元）

- 每条规则：至少 1 个正例 + 1 个近似反例（长度不足、前缀相近、`_test_` Stripe 键、`EXAMPLE` AWS 键）。
- 占位符：`postgres://user:${DB_PASS}@host`、`mysql://root:<password>@h`、`Bearer <token>`、`Bearer YOUR_TOKEN_HERE` 均不报。
- `private_key_block`：仅头部文字不报；头部 + base64 行报。
- `openai_api_key`：长短横线标识符不报。
- 行号：frontmatter 与 body 区分、body 行号为正文相对、CRLF 与 LF 一致。
- `format_findings` 输出不含任何样本子串（逐一断言 `sample not in message`，并断言样本前 8 字符也不在其中）。
- `redact_text` 替换后不含原文。

### 8.2 写入路径（扩展 `test_guards_and_writer.py` / `test_storage_modes.py`）

- `create` 含凭据 → `SECRET_DETECTED`；目标目录无新卡、无 `.memdock_tmp_*`、`private/backups/` 无新增、索引未失效。
- `update`（`body`、`replace`、字段值）引入凭据 → 拒绝，原文件字节不变。
- 旧卡含凭据：`update` 其他字段被拒且提示含 `Existing card content`；`update` 移除凭据成功；`delete` 成功。
- `in_repo` 模式：拒绝后 `.memdock/` 下文件集合与写入前完全一致。
- 错误信息不含凭据原文。
- profile 写入含凭据 → 拒绝。
- MCP 层：`mem_write` 返回 `{"error": {"code": "SECRET_DETECTED", ...}}`。

### 8.3 导入路径（扩展 `test_cli_and_import.py` / `test_migrate_and_benchmark.py`）

- markdown / obsidian：混合干净与含凭据文件，dry-run 与正式导入均跳过后者，`skipped_secrets`、`secret_findings` 正确，stderr 有 `[WARN]` 且不含原文。
- `--allow-secrets`：照常导入，`allowed_secret_files` 列出，仍有 `[WARN]`。
- legacy stage：同上两组，且暂存后校验通过。
- 源目录始终未被修改。

### 8.4 MCP 元数据（扩展 `test_mcp_server.py`）

- `list_tools` 恰好 3 个工具；每个工具 `annotations` 四个 hint 与 §2 表格完全一致；序列化后为 camelCase。

### 8.5 行号与隐私块（扩展 `test_frontmatter_and_cards.py` / `test_mcp_server.py`）

- 前言 + 多级标题 + 围栏代码块内伪标题：各章节 `start_line` / `end_line` 正确、相邻章节首尾相接、覆盖全部行。
- 无标题正文、空正文（`0, 0`）、CRLF 正文。
- `extract_section` 返回的行号与 `build_outline` 一致。
- `<private>`：单块、多块、嵌套、未闭合、孤立闭合、围栏内标签、同行开闭、跨章节；`has_private_blocks` 顶层与分章节计算正确。
- `mem_read` 三种模式新增键存在且类型正确；既有键与值不变。
- `mem_index`：含 `<private>` 与凭据的卡片 snippet 不含其原文，结果仍为 8 键。
- `DATA_BOUNDARY_NOTICE` 包含 `<private>` 与 `regardless of card visibility`。

### 8.6 Agent 引导（F5）

- 初始化握手结果包含 `instructions`；`normal` 与 `profile_curation` 内容不同；可解析绑定时包含 `space_id` 与扩展字段名单，且不含任何绝对路径。
- `mem_write` 的 `changes` schema：核心字段、枚举值与 `cards.py` / `writer.py` 常量一致（直接从常量比对，防漂移）。
- 非法字段报错包含 `Allowed fields:` 且列出本空间扩展字段；非法 `lifecycle` / `validity` 报错列出合法值。
- 生成的规则文件包含“写卡规范”小节；Cursor `.mdc` 头部 `alwaysApply` 仅出现一次。

### 8.7 零配置安装（F6，全部在 `tmp_path` 下的临时 Git 仓库与临时 `memory_home` 中执行）

- 无参数 `memdock init`（工作区 = 临时目录）：`space_id` 由目录名推导；子目录中执行时取 Git 根目录。
- slug 规则：中文/空格/大写目录名、超长目录名、与已有空间冲突时追加后缀。
- 已绑定工作区重复执行：`already_bound`、退出码 0、文件内容字节不变。
- 客户端识别：单标记、多标记（全部配置）、无标记（退出码 3 + `needs_client` JSON）、`MEMDOCK_CLIENT`、逗号分隔多客户端。
- `--dry-run`：不产生任何文件、`config.toml` 不变。
- `--json` 输出：`files_written` 均为相对路径，全文不含 `memory_home` 绝对路径。
- 临时环境检测：模拟 `sys.executable` 位于 uv 缓存目录时拒绝，`--allow-ephemeral` 放行。
- `--link-rules`：首次追加、重复执行仅替换标记块、不影响文件其他内容；未传时不触碰 `AGENTS.md` / `CLAUDE.md`。
- V1.5 显式参数写法的既有测试全部保持通过。

### 8.8 回归与卫生

- 全量 `uv run --no-sync pytest -v`：0 失败、0 警告，既有 116 项全部保留。
- `tests/test_repo_hygiene.py` 通过（覆盖 `src`、`templates`、`tests`、`docs`、`.github`、`README.md`）。
- `pyproject.toml` `dependencies` 仍只有 `mcp` 一项。

## 9. 实施顺序（小步提交）

1. H1 + H2（依赖声明与版本号），跑全量回归。
2. F2 ToolAnnotations + 测试。
3. F3 `SectionInfo` / `SectionContent` 行号 + `mem_read` 追加键 + 测试。
4. F4 `<private>` 识别、`mem_read` 标记、`DATA_BOUNDARY_NOTICE`、snippet 脱敏 + 测试。
5. F1-a `secret_scan.py` 与单元测试。
6. F1-b 写入路径接入（writer / profile / errors）+ 测试。
7. F1-c 导入路径接入（migrate / cli）+ 测试。
8. F5 `instructions`、`changes` schema、可纠错报错、写卡规范与模板修复 + 测试。
9. F6 `init` 默认值推导、客户端识别、`--dry-run` / `--json` / `--link-rules`、临时环境检测 + 测试。
10. 新增 `docs/INSTALL_FOR_AGENTS.md`；更新 `README.md`（含“让 Agent 帮你安装”）、`docs/ACCEPTANCE_REPORT.md`；全量回归与卫生检查。

## 10. 已确认决策（2026-12-22）

1. 依赖声明为 `mcp>=2.4.0,<3`。
2. 新增 `ErrorCode.SECRET_DETECTED`。
3. snippet 层对存量凭据做 `[redacted]` 脱敏，纳入 V1.6。
4. 本设计稿随仓库保存于 `docs/superpowers/specs/`。
5. 无客户端信号时以退出码 3 + `needs_client` 交由 Agent 询问。
6. `--link-rules` 默认关闭。
7. 仓库地址在发布前曾使用占位符，现已替换为 `https://github.com/Blaze1991124/MemDock`。
