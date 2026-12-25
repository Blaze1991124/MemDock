# MemDock V1.7 设计规范：个人总控模式（Hub）、全局摘要与做梦底座、人脉管理及多源导入增强

- **状态**：已确认（Approved — 已通过二轮独立架构/安全 Review 并获用户批准）
- **基线版本**：`0.3.2`（V1.6，141 项测试全通过）
- **目标版本**：`0.4.0`（架构代号 V1.7，分 M1 核心闭环 + M2 多源导入增强两个里程碑交付）
- **范围**：个人总控模式与非项目纯聊天入口（`mode="hub"`）、全局摘要层（`user/digest/`）与离线雷达（`overview` / `dream-audit`）、人脉关系管理（`people/` + 隔离感知动态反链）、历史记忆与多工具导入增强（`memdock import`），并为下一阶段 V2.0 跨终端远程 Token 认证预留 `SessionCapabilities` 权限边界。

---

## 1. 背景与意图（Intent & Why）

MemDock V1.6 已建立起稳固的单项目记忆护栏，但在个人全场景长期使用中存在四个核心缺口：

1. **项目隔离与个人全局视角的张力**：工作区 1:1 绑定空间能有效防止串味与泄密，但用户同时拥有多个项目（工作、副业、生活、投研），缺少在“个人全局视角”下一次检索全部授权记忆、盘点全局待办的入口。
2. **非项目纯聊天状态无法加载记忆**：在 Antigravity、Claude Desktop 等宿主中未打开任何具体项目目录（无工作区根）时，当前 `normal` 模式直接报 `SPACE_UNBOUND`，导致日常随口对话无法使用个人记忆。
3. **缺少跨空间的全局“做梦”提炼与摘要层**：`profile_curation` 仅提取匿名 `profile_hint` 写入长期偏好 `user/profile.md`，无法在定期整理时通读各空间具体正文，也缺少存放“当前全盘态势与阶段记忆摘要”的专属位置。
4. **缺少跨项目的人脉管理与平滑迁移**：人是跨项目复用的实体，事落在各个项目空间里；当前缺少外置人脉实体库、隔离感知的“人 ↔ 事”动态反链，以及将历史人物目录、CSV、Notion、JSON 与单文件记忆增量迁入 MemDock 的工具链。

---

## 2. 目标、非目标与反目标

### 2.1 目标（Goals）
- **G1**：在不破坏普通项目 1:1 严格隔离的前提下，提供 `mode="hub"` 个人总控模式，支持独立总控工作区、项目内按需双挂（`--attach`）以及无项目纯聊天全局配置片段（`--global-snippet`）。
- **G2**：建立 `user/digest/` 全局摘要区，并配套离线只读 CLI（`memdock overview` 与 `memdock dream-audit`）及标准做梦规则模板，使 Agent 能在 `hub` 模式下通读各空间正文、输出待确认简报并在用户批准后更新全局摘要与人脉。
- **G3**：建立强制外置的 `<MEMORY_HOME>/people/` 人脉关系层，吸收实战治理心法（不可变 ID、别名/近音消歧、核验状态与日期、人/事职责解耦、分级回写），并实现受当前会话授权边界严格约束的动态反链 `related_cards`。
- **G4**：补齐多源只读导入工具链（人脉 Markdown/CSV、`--link-people` 自动挂载人↔事引用、Notion/JSON/单文件拆卡、源指纹幂等增量导入）。
- **G5**：通过统一 `SessionCapabilities` 权限对象收口所有会话能力，为后续 V2.0 远程 Streamable HTTP + Scoped API Token 认证奠定零返工架构基础。

### 2.2 非目标（Non-Goals）
- V1.7 **不实现** Streamable HTTP 网络传输层、远程多设备同步协议、用户账号/OAuth 2.1 或 API Token 签发服务（归属 V2.0）。
- V1.7 **不实现** 重型人际关系图谱数据库（如复杂多跳组织树、CRM 销售漏斗或日程推送引擎）；组织归属与人物互链通过 `org` 字段与正文 `[[p_xxxx]]` 满足。
- V1.7 **不引入** 向量数据库、Embedding 模型或内核级 LLM API 调用；语义提炼与“做梦”总结完全由宿主 Agent 执行。
- V1.7 **不改变** `normal` 模式下普通项目工作区对其他空间的不可见性（不在 `normal` 模式内置全局透视工具）。

### 2.3 反目标（Anti-Goals）
- 任何情况下**不得**新增第 4 个 MCP 工具，或破坏 `mem_index` 严格 8 键 `IndexEntry` 契约。
- 任何情况下**不得**让 `people/`、`user/`（含 `digest/`、`profile.md`、`catalog.md`）或 `private/` 落入 `in_repo` 项目代码仓。
- 任何情况下**不得**在 `normal` 项目会话的 `people` 反链中泄露未授权空间的卡片标题、ID、计数或存在性。
- 任何情况下**不得**静默修改用户全局客户端配置文件或团队 `.gitignore`，也不得引入交互式 `input()` 提示。

---

## 3. 架构硬约束（Invariants）

1. **严格 3 MCP 工具**：`mem_index`、`mem_read`、`mem_write`，保持标准 `ToolAnnotations`。
2. **严格 8 键 `IndexEntry`**：`id`, `layer`, `title`, `status_summary`, `business_fact_as_of`, `updated`, `version`, `snippet`。
3. **零新增运行期依赖**：`pyproject.toml` 维持 `dependencies = ["mcp>=2.4.0,<3"]`，全部新能力基于 Python 3.11+ 标准库。
4. **写路径 Fail-Closed 安全管线一致**：`people/` 与 `user/digest/` 的写入必须同样经过宿主审批、双闸只读校验、`base_version` 乐观锁、11 类 `secret_scan.py` 凭据拦截（`SECRET_DETECTED`，零原文回显）、`FileLock`、写前快照（`private/backups/`）及可恢复软删回收站（`private/trash/`）。
5. **100% 向后兼容**：V1.3–V1.6 `config.toml`（无 `[people]`、无 `[digest]`、无 `people_access`）、旧 `memdock-*` 入口脚本、`normal` 会话下不带空间前缀的 `m_xxxx` 卡片 ID 全部原样可用。
6. **跨平台与 UTF-8 无 BOM**：所有文本文件显式 UTF-8 无 BOM 读写，跨盘移动复用 `_safe_replace_file`，路径规范化复用 `canonical_path`/`canonical_key`。

---

## 4. 架构方案对比与选型（Approaches）

在架构设计阶段共评估了 3 套主方案与 2 项子边界决策：

| 方案 | 核心思路 | 取舍与结论 |
| --- | --- | --- |
| **方案 A（选定）**：统一 3 工具内核演进（`mode="hub"` + 外置 `people/` + `user/digest/` + `SessionCapabilities`） | 在现有 MCP Server 中新增与 `profile_curation` 平行的 `mode="hub"`；将 `people/` 与 `user/digest/` 作为强制外置一等实体层接入现有 3 工具；所有访问统一经 `SessionCapabilities` 鉴权。 | 100% 守住 3 工具、8 键索引与零依赖不变量；人-事反链隔离感知且零双写；权限模型直接衔接 V2.0 Token。**采用。** |
| **方案 B**：将人脉塞入 `spaces/people/L1/` 复用普通空间 | 不新增 `people/` 模型，靠跨空间联合索引同时挂载业务空间与 `people` 空间。 | 人物卡无 L0/L1/L2 语义，别名/消歧加权与普通事实卡混杂；普通项目挂载人脉时易破坏 1:1 隔离边界。**放弃。** |
| **方案 C**：SQLite 关系图谱子系统 + 新增 `mem_people`/`mem_overview` MCP 工具 | 用 `sqlite3` 维护实体关系表并新增第 4/5 个 MCP 工具。 | 违背“Markdown 为唯一事实源”与“严格仅 3 工具”两项核心不变量，增加双源同步复杂度与模型选工具噪音。**放弃。** |

**关于项目内临时查全局的方案选型**：不新增第 4 个 MCP 工具 `mem_overview`（避免团队仓标题泄密与破坏 3 工具契约），改由同一套 `mode="hub"` 同时支撑三种接入方式——① 独立总控工作区（默认）、② 用户级全局配置片段（`--global-snippet`，解决非项目纯聊天加载）、③ 信任工作区按需双挂只读实例（`--attach`）；离线 `memdock overview` 保持纯人类 CLI。

---

## 5. 详细设计

### 5.1 统一会话权限模型（`SessionCapabilities`）

抽离不可变权限对象 `SessionCapabilities`（建议置于 `security.py` 或独立模块），作为 `server.py` 所有工具路由的唯一授权依据：

```python
@dataclass(frozen=True)
class SessionCapabilities:
    mode: str                         # "normal" | "hub" | "profile_curation"
    allowed_spaces: tuple[str, ...]   # 当前会话可读的有序 space_id 列表
    writable_spaces: tuple[str, ...]  # 当前会话可写的 space_id 列表（hub/curation 为空）
    people_access: str                # "none" | "read_only" | "read_write"
    digest_access: str                # "none" | "read_only" | "read_write"
    profile_access: str               # "none" | "read_only" | "curate"
```

**不同模式到 `SessionCapabilities` 的映射规则**：

| `mode` | `allowed_spaces` | `writable_spaces` | `people_access` | `digest_access` | `profile_access` |
| --- | --- | --- | --- | --- | --- |
| `normal` | `(binding.space_id,)` | `(binding.space_id,)`（仍受双闸控制） | 读取 `binding.people_access`（默认 `"none"`） | `"none"` | `"read_only"` |
| `hub`（默认） | 显式列表或 `"*"` 解析出的全部已配置空间（扣除 `exclude_spaces`） | `()`（业务空间严格只读） | `"read_write"`（写仍受全局 + `[people].read_only` 双闸与审批控制） | `"read_write"`（写仍受全局 + `[digest].read_only` 双闸与审批控制） | `"read_only"` |
| `hub`（`--hub-read-only`） | 同上 | `()` | `"read_only"`（硬降级，拒写返回 `READ_ONLY`） | `"read_only"`（硬降级，拒写返回 `READ_ONLY`） | `"read_only"` |
| `profile_curation` | 显式 `allowed_spaces`（仅经不透明 token 暴露 `profile_hint`） | `()` | `"none"` | `"none"` | `"curate"`（写仍受双闸与审批控制） |

**会话级 Pin、防跨工作区提权与空库引导语义**：
- **`normal` 模式必须 Pin 规范化工作区路径（防共享空间越权提权）**：`_resolve_normal_context()` 在首次解析后同时 Pin `pinned_workspace`（规范化路径）与 `pinned_space_id`，后续每次重载 `config.toml` 时通过 `config.resolve_workspace(pinned_workspace)` 取回**本工作区**的 `SpaceBinding`（并校验其 `space_id == pinned_space_id`，变更则报 `SPACE_UNBOUND`）。严禁仅凭 `get_space_binding(pinned_space_id)` 取第一个匹配项，防止同享同一 `space_id` 的不同工作区互相串用 `people_access`。
- `load_config()` 保持 fail-closed 不变（缺失 `config.toml` 时仍抛 `SPACE_UNBOUND`），但允许合法的 `config.toml` 包含空的 `bindings = []`（`normal` 模式解析工作区时仍自然报 `SPACE_UNBOUND`，而 `hub` 模式可正常启动）。
- 当 `<MEMORY_HOME>/config.toml` 尚不存在时，`memdock hub`（含独立工作区与非 `--dry-run` 的 `--global-snippet`）自动引导创建一份最小合法 `config.toml`（`read_only = false`、`[profile] read_only = true`、`[people] read_only = <cli --people-read-only 或 false>`、`[digest] read_only = <cli --digest-read-only 或 false>`、`bindings = []`），确保纯聊天/仅用人脉的新用户一步开箱即用。
- 当 `hub` 以 `--allowed-spaces "*"` 启动时，解析 `config.toml` 中所有去重 `space_id`（按声明顺序），再扣除 `--exclude-spaces` 指定的空间；若 `bindings` 为空，则 `allowed_spaces = ()`，仍可正常读写 `people`、`digest` 与读 `user_profile`。
- 若显式传入具体 `allowed_spaces` 列表（非 `"*"`），沿用既有严格校验：列表非空且每个 `space_id` 必须存在于 `config.toml`，否则抛 `SPACE_UNBOUND`。
- 每次工具调用重新加载 `config.toml` 以感知只读开关变更；对于 `"*"` 模式，同步刷新当前有效空间列表（仍严格扣除 `exclude_spaces`）；对于显式白名单模式，维持会话级 Pin。
- **V2.0 演进边界**：未来远程 HTTP 传输层只需验证 Bearer Token 后构造同名 `SessionCapabilities` 传入核心处理器，无需修改业务逻辑。

---

### 5.2 个人总控模式（`mode="hub"`）与非项目入口

#### 5.2.1 服务端启动参数与 Tool Schema 扩展（`server.py`）
- `--mode` 扩展为 `("normal", "profile_curation", "hub")`。
- `--allowed-spaces`：在 `hub` 模式下支持 `"*"` 或逗号分隔列表；**`memdock serve --mode hub` 缺省 `--allowed-spaces` 时默认为 `"*"`**。
- 新增 `--exclude-spaces`：逗号分隔的空间 ID 黑名单，仅用于 `hub` 模式（非 `hub` 传入报 `INVALID_ARGUMENT`）。
- 新增 `--hub-read-only`：仅允许在 `mode="hub"` 使用，与 `--write-policy` / `--host-approval-verified` 互斥（冲突报 `INVALID_ARGUMENT`）；启用后将 `SessionCapabilities` 的 `people_access` 与 `digest_access` 强制降级为 `"read_only"`，`mem_index` 正确返回 `people_read_only=true` / `digest_read_only=true`，任何 `mem_write` 立即返回 `READ_ONLY`。
- `hub` 模式下**不要求** `--workspace` 且**不调用** MCP `ListRootsRequest`；与 `profile_curation` 一致，传入非空 `--workspace` 抛 `INVALID_ARGUMENT`。
- **Tool Schema 随 `mode` 精准同步**：`_build_tool_definitions(mode)` 与 `_build_changes_schema(mode)` 按模式暴露对应 `layer` 枚举与字段说明：
  - `normal`：`layer` 包含 `L0 | L1 | L2 | profile | people`（并说明 `people` 需工作区开启 `people_access`）；
  - `hub`：`layer` 包含 `L0 | L1 | L2 | profile | people | digest`，且 `mem_write.changes` 自描述 `people`（`name`, `aliases`, `disambiguation`, `org`, `role`, `relationship`, `status`, `identity_verified_as_of`, `last_contact_at`, `visibility`, `tags`, `body`, `replace`）与 `digest`（`title`, `digest_kind`, `period`, `covered_spaces`, `business_fact_as_of`, `visibility`, `tags`, `body`, `replace`）核心字段，避免诱导模型误传业务卡字段。

#### 5.2.2 跨空间复合逻辑 ID 约定
- 为避免多空间卡片 `m_xxxx` 碰撞且零路径泄露：
  - `normal` 模式：保持单段 ID `m_xxxxxxxx`（100% 兼容现有行为）。
  - `hub` 模式：所有业务空间卡片统一使用复合逻辑 ID `<space_id>/<card_id>`（例如 `work/m_1a2b3c4d`）。
  - 全局实体无空间前缀：`user_profile`、`p_<hex>`（人脉卡）、`d_<hex>`（摘要卡）。
- 解析与安全校验：在 `hub` 模式下解析 `<space_id>/<card_id>` 时，必须严格校验恰好含一个 `/`、`<space_id>` 在 `capabilities.allowed_spaces` 中、`<card_id>` 非空；任何未授权空间或非法格式一律返回统一 `NOT_FOUND`（`"Resource not found."`），不泄露该空间是否存在。
- **Agent 握手指令约定**：`hub` 模式下的 MCP `instructions` 必须显式说明：`mem_index` 返回的复合 ID（如 `work/m_1a2b3c4d`）中 `<space_id>/` 前缀为空间归属标识，调用 `mem_read` 时必须原样传递，严禁剥离前缀。

#### 5.2.3 三工具在 `hub` 与 `normal` 模式下的路由与容错契约
1. **`mem_index(query, layer, limit, cursor)`**：
   - `layer` 枚举扩展为 `L0 | L1 | L2 | profile | people | digest`（`normal` 模式下调用 `layer="digest"` 返回 `INVALID_ARGUMENT` 提示仅 `hub` 模式可用）。
   - 新增前缀过滤 `space:<space_id>`（仅在 `hub` 模式生效；多个 `space:` 取**并集**；目标不在 `allowed_spaces` 中直接忽略/返回空页，不泄露存在性；仅含 `space:<id>` 无自由词且 `layer=None` 时与 `tag:` 保持一致，返回目标空间全部活跃层 `L0/L1/L2`；若同时指定 `layer in {"people", "digest", "profile"}`，忽略 `space:` 或返回 `INVALID_ARGUMENT`——明确约定：**与全局层混用 `space:` 返回 `INVALID_ARGUMENT`**）。可与 `project:`、`scope:`、`tag:` 组合。
   - **跨空间单卡/异常空间容错**：在 `hub` 模式下跨空间扫描时，若某个空间存在个别损坏卡片（非 UTF-8、非法 frontmatter）或单空间 `DUPLICATE_ID`，容错跳过问题卡片/问题空间并向 `stderr` 输出 `[WARN]`，绝不因 10 个空间中的 1 张坏卡拖垮整次全局检索（离线 `overview` / `dream-audit` 同理，且将异常明细纳入报告）。
   - **空查询默认开局视图（`query` 为空且 `layer is None`）**：
     - `items`：聚合所有 `allowed_spaces` 的活跃 `L0` 卡片（按 `updated` 降序、再按 `space_id` 与 `id` 字典序稳定排序），每条返回严格 8 键 `IndexEntry`（`id` 为 `space_id/m_xxxx`）。
     - 顶层附带（仅 `offset == 0`）：
       - `"profile_entry"`：`user_profile` 8 键条目或 `None`；
       - `"digest_entry"`：当前活跃全局摘要卡（优先 `digest_kind == "active"` 最新一条，否则最新一条摘要卡）的 8 键条目或 `None`。
     - 顶层返回 `"mode": "hub"`、`"allowed_spaces": [...]`、`"people_read_only": bool`（综合 `capabilities.people_access != "read_write"` 与双闸）、`"digest_read_only": bool`（综合 `capabilities.digest_access != "read_write"` 与双闸）。
   - 当 `query` 非空且 `layer is None`：跨所有 `allowed_spaces` 检索 `L0/L1/L2`（若未限定 `space:`，同步检索 `digest` 并按相关性分数统一排序）；检索人脉统一显式指定 `layer="people"`，语义清晰且无噪音。
2. **`mem_read(id, mode, section)`**：
   - `id == "user_profile"` → 只读用户画像；
   - `id.startswith("p_")` → 在 `people_access != "none"` 时读取全局人脉卡并附带动态反链；在 `normal` 且 `people_access == "none"` 时**回退查询当前绑定空间的普通卡片**（兼容历史导入可能存在的 `p_*` 业务卡；空间中不存在则仍返 `NOT_FOUND`，零探测泄露）；
   - `id.startswith("d_")` → 在 `hub` 模式下读取全局摘要卡（支持 `outline`/`section`/`full` 预算降级与行号）；在 `normal` 模式下回退查询当前绑定空间普通卡片（不存在返 `NOT_FOUND`）；
   - `"/" in id`（仅 `hub` 模式）→ 按 `space_id/card_id` 读取对应授权空间卡片正文（支持 `outline`/`section`/`full`、行号溯源、`has_private_blocks`、`DATA_BOUNDARY_NOTICE`；`same_space_refs` 格式化为 `space_id/m_yyyy` 方便直接二次 `mem_read`）。
3. **`mem_write(action, layer, id, base_version, changes, summary, evidence)`**：
   - **参数一致性硬校验**：若 `action == "create"` 却传入非空 `id`，或 `layer` 与 `id` 前缀矛盾（如 `layer="people"` 配 `id="d_xxxx"`、`layer="digest"` 配 `id="p_xxxx"`），一律拒绝返回 `INVALID_ARGUMENT`。
   - `hub` 模式下：
     - `layer in {"L0", "L1", "L2"}` 或 `id` 含 `/` → 拒绝返回 `READ_ONLY`；
     - `layer == "profile"` 或 `id == "user_profile"` → 拒绝返回 `INVALID_ARGUMENT`；
     - `layer == "people"` 或 `id.startswith("p_")` → 若 `capabilities.people_access != "read_write"` 返回 `READ_ONLY`，否则校验双闸与宿主审批后执行；
     - `layer == "digest"` 或 `id.startswith("d_")` → 若 `capabilities.digest_access != "read_write"` 返回 `READ_ONLY`，否则校验双闸与宿主审批后执行。
   - `normal` 模式下：
     - `layer == "digest"` → 返回 `INVALID_ARGUMENT`（提示仅 `hub` 模式可写全局摘要）；
     - `layer == "people"` 或（`people_access != "none"` 且 `id.startswith("p_")`）：`people_access == "none"` 返回 `INVALID_ARGUMENT`、`people_access == "read_only"` 返回 `READ_ONLY`、`people_access == "read_write"` 校验四闸与宿主审批后执行。

#### 5.2.4 CLI 命令 `memdock hub`
提供三种清晰分流的部署模式（均支持 `--allowed-spaces` [默认 `"*"`]、`--exclude-spaces`、`--write-policy` [默认 `ask_all`]、`--lang en|zh`、`--dry-run`、`--json`、`--memory-home`）：

1. **独立总控工作区（默认模式）**：
   `memdock hub --workspace <dir> --client <client> [--allowed-spaces "*"] [--people-read-only true|false] [--digest-read-only true|false] [--allow-update]`
   - **防覆盖保护**：若 `<dir>` 已存在于 `config.toml` 的 `[[bindings]]` 中，拒绝执行独立模式（提示改用 `--attach` 或另选独立目录），防止覆盖既有项目规则。
   - 类比 `memdock curate`，在独立目录生成客户端配置与规则文件（含标准“做梦”流程与总控规则；Antigravity 下生成 `.agents/plugins/memory-hub-hub/`，MCP `server_key = "hub"`，暴露服务名 `memory-hub-hub_hub`，`hooks.json` 调用 `mem_write_gate.py --mode hub --expected-server memory-hub-hub_hub`），自动管理 `.git/info/exclude`，**不污染 `[[bindings]]`**。
   - 生成的 MCP Server 启动参数**始终携带 `--write-policy <policy>`（默认 `ask_all`）**，使用户后续只需在 `config.toml` 切换 `[people].read_only` / `[digest].read_only` 即可放开或冻结写入，不会因缺少 `--write-policy` 被 `APPROVAL_UNVERIFIED` 阻塞。
   - 若 `<MEMORY_HOME>/config.toml` 不存在（且非 `--dry-run`），自动引导创建最小 `config.toml`（尊重 CLI 传入的 `--people-read-only` / `--digest-read-only`）；若已存在，仅在显式传入 `--allow-update` 与对应开关时更新 `[people].read_only` / `[digest].read_only`。
2. **项目内按需附加只读总控（`--attach`）**：
   `memdock hub --attach --workspace <existing_project_dir> --client <client> [--allowed-spaces ...]`
   - **前置校验**：要求 `<existing_project_dir>` 必须是已绑定工作区，且 `--client` 必须位于该工作区既有客户端列表中且支持工作区文件配置（拒绝未绑定目录以及零工作区落盘的 `claude-desktop` / `generic`）。
   - 启动参数固定传入 `--hub-read-only`（不传 `--write-policy`），确保项目内附加的 Hub 实例 **100% 纯只读**（包括对 `people` 与 `digest` 也只读）。
   - **各客户端合并策略与服务命名对齐**：
     - `claude-code` / `cursor` / `codex`：在已有 `.mcp.json` / `.cursor/mcp.json` / `.codex/config.toml` 中幂等追加独立的 `memdock-hub` Server 条目，不覆盖项目主 Server，并增量维护 `.git/info/exclude`。
     - **`antigravity`（单插件防 Hook 碰撞 + 精确服务名对齐）**：将只读 Hub 嵌入当前工作区既有项目插件 `memory-hub-<slug>` 的 `mcp_config.json` 中，固定使用 `server_key = "hub"`（对应 Antigravity 实际暴露服务名 `memory-hub-<slug>_hub`）；同步更新该插件 `hooks.json` 向 `mem_write_gate.py` 传入 `--allow-read-only-server memory-hub-<slug>_hub`。`mem_write_gate.py`（与 `templates/workspace-plugin/hooks/mem_write_gate.py` 保持字节一致）先完成常规工作区绑定校验，再对 `--allow-read-only-server` 仅放行 `mem_index`/`mem_read`，对其 `mem_write` 始终返回 `deny`；`adapters.py` 的 `verify_client_alignment()` 在检测到附加 Hub 时允许 `mcpServers` 键集合为 `[slug, "hub"]`。
   - **多客户端持久化与更新保真**：`--attach` 在 `config.toml` 对应 `[[bindings]]` 条目持久化 `hub_clients = [...]`（如 `["antigravity"]` 或 `["antigravity", "codex"]`，非空即代表已附加）、`hub_allowed_spaces = [...]`、`hub_exclude_spaces = [...]`（均不纳入共享空间一致性签名）。后续在该工作区执行 `memdock init/bind --allow-update` 时，必须**自动保留并重建**已有 `hub_clients` 的附加 Hub 配置与 Hook 参数，防止覆写导致 `memdock verify` 漂移。
3. **非项目纯聊天用户级全局片段（`--global-snippet`）**：
   `memdock hub --global-snippet --client <antigravity|claude-desktop|claude-code|cursor|codex|generic> [--allowed-spaces "*"] [--exclude-spaces ...] [--hub-read-only] [--output <path>]`
   - **绝不触碰用户全局配置文件**；在标准输出（或 `--output` 文件）输出可直接粘贴到宿主全局 MCP 设置的 JSON/TOML 片段以及一段简明的全局使用规则（说明：无项目时用 `memdock-hub` 读 `user_profile` + `user_digest`；有项目专属 `memdock-*` 实例时优先用项目实例）。若 `<MEMORY_HOME>/config.toml` 尚不存在（且非 `--dry-run`），同步引导创建最小 `config.toml`。
   - **安全分级边界（软防线风险提示与默认只读）**：用户级全局 `memdock-hub` 在用户打开团队/保密代码仓时仍对宿主可见，单纯依赖规则提示属于软防线。因此：
     1. `--global-snippet` 支持 `--hub-read-only`（**默认开启只读**；仅当用户显式传 `--allow-hub-write` 时才发射 `--write-policy <policy>` 允许写 `people`/`digest`）；
     2. 生成的指引与文档中明确提示：对高保密团队仓，优先采用「独立 Hub 工作区」（不配用户级全局 Hub），或在全局 Hub 中使用 `--exclude-spaces` 排除高敏个人空间，并在宿主侧开启工具调用确认。

---

### 5.3 全局记忆摘要层（`user/digest/`）与“做梦”底座

#### 5.3.1 存储布局与 Schema
- 路径：`<MEMORY_HOME>/user/digest/d_<8hex>.md`（强制外置，严禁进入任何项目仓）。
- Frontmatter 字段：
  - 系统受管：`id`（`d_<8hex>`，系统生成）、`updated`（`YYYY-MM-DD`，系统维护）。
  - 核心可写字段：`title`（必填 on create）、`digest_kind`（枚举 `"active"` | `"periodic"`，默认 `"active"`）、`period`（可选字符串，如 `"2026-W52"` 或 `"2026-12"`）、`covered_spaces`（可选字符串列表，记录覆盖了哪些空间）、`business_fact_as_of`（可选 `YYYY-MM-DD`）、`visibility`（`"private"` | `"shareable"`，默认 `"private"`）、`tags`（可选字符串列表）、`body` / `replace`。
- 约束：
  - **覆写 vs 归档约定**：日常全盘态势总览（`digest_kind: "active"`）在规则与 `instructions` 中约定**原地更新同一张活跃摘要卡**（类似 L0 覆写制，避免无限堆叠活跃总览）；周/月度阶段复盘使用 `digest_kind: "periodic"` 新建归档卡。若存在多张 `active` 摘要，服务端不强删旧卡，空查询 `digest_entry` 稳定选取 `updated` 最新（同日按 `id` 字典序）的一张。
  - 完整走 `secret_scan.py`（`SECRET_DETECTED`）、`FileLock`（`private/locks/digest.lock`）、`private/backups/` 写前快照、`private/trash/` 软删回收站、乐观锁 `base_version`、`<private>` 段落脱敏。
  - 在 `mem_index(layer="digest")` 中返回标准 8 键：`layer="digest"`、`status_summary=digest_kind`（`"active"` / `"periodic"`）。
  - 索引缓存独立按 `(mtime_ns, size, ino)` 维护，零冷启动负担。

#### 5.3.2 离线总览 CLI：`memdock overview`
- 严格离线 CLI，**永不暴露为 MCP 工具**。
- 命令：`memdock overview [--memory-home <dir>] [--spaces a,b] [--write-catalog] [--json]`
- 功能：
  1. 扫描所有（或指定）已绑定空间，统计存储模式、`read_only` 状态、L0（活跃/关闭）/L1（有效/历史）/L2 数量，并列出每个空间最新的活跃 L0 卡片标题与日期。
  2. 汇总 `people/` 卡片总数与 `status: unverified` 待核验计数。
  3. 汇总 `user/digest/` 最新活跃摘要标题与 `updated` 日期，以及 `user/profile.md` 存在与否。
  4. 传入 `--write-catalog` 时，原子写入派生人类只读总目录 `<MEMORY_HOME>/user/catalog.md`（头部明确标注 `Generated by memdock overview — read-only derived view, safe to regenerate`，同样经 `strip_private_blocks` + `redact_text` 脱敏，绝不泄密）。

#### 5.3.3 离线做梦雷达 CLI：`memdock dream-audit`
- 严格离线只读 CLI，**绝不修改任何卡片或索引文件**。
- 命令：`memdock dream-audit [--memory-home <dir>] [--since YYYY-MM-DD] [--stale-days 30] [--spaces a,b] [--json]`
- 扫描输出（JSON 与可读文本双格式）：
  1. `recent_changes`：按空间分组，列出 `updated >= since` 或文件 `mtime >= since` 的卡片元数据（`id`, `layer`, `title`, `status_summary`, `business_fact_as_of`, `updated`），供 Agent 在 `hub` 模式下精准 `mem_read` 正文，无需全库盲读。
  2. `overdue_reviews`：`review_due < today` 且仍活跃的卡片。
  3. `stale_active_l0`：超过 `stale-days`（默认 30 天）未更新的活跃 L0 卡片。
  4. `unverified_people`：`people/` 中 `status == "unverified"` 的人物卡清单。
  5. `broken_links`：各空间卡片与人脉卡中指向不存在的 `[[m_xxxx]]`、`[[p_xxxx]]` 或 `people`/`parent_id` 字段的失效引用（自动忽略围栏代码块）。
  6. `duplicate_titles`：同一空间（或 `people/` 内部）规范化后重名的卡片提醒。

#### 5.3.4 标准“做梦”工作流模板
在 `hub` 生成的规则文件中内置精简中英双语「做梦四步法」指令：
1. 调用或请用户运行 `memdock dream-audit --since <date> --json` 摸底定位增量与异常；
2. 在 `hub` 会话下通过 `mem_read("space/m_xxxx")` 逐篇精读变更卡片具体正文（长卡先 `outline` 再 `section`）；
3. 输出统一编号的**待确认做梦简报**（拟更新的全局摘要要点、拟新增/核验的人脉条目、建议在各项目空间降级或归档的旧卡清单）——**严禁静默落盘**；
4. 待用户勾选确认编号后，经 `mem_write` 更新 `user/digest/` 与 `people/`。

---

### 5.4 人脉关系管理模块（`<MEMORY_HOME>/people/`）

#### 5.4.1 存储布局与不可变主键
- 物理目录：`<MEMORY_HOME>/people/`（强制外置，**严禁**存在于 `in_repo` 项目目录下；`config.py` 空间重叠校验同步覆盖 `memory_home / "people"`，禁止任何 `in_repo` 空间指向或包含 `people/`）；写操作统一加排他锁 `<MEMORY_HOME>/private/locks/people.lock`。
- 文件名与主键：`p_<8hex>.md`（由系统在 `create` 时通过 `secrets.token_hex(4)` 唯一分配；导入时按确定性哈希分配并防冲突）。使用不可变 ID 彻底消除同名碰撞与改名断链问题。

#### 5.4.2 人物卡 Schema 与治理规则
吸收实战治理心法，内核保持通用极简，行业字段通过配置扩展：

| 字段 | 类别 | 类型与约束 | 说明 |
| --- | --- | --- | --- |
| `id` | 系统受管 | `^p_[a-f0-9]+$` | 不可变主键，禁止用户修改 |
| `updated` | 系统受管 | `YYYY-MM-DD` | 维护日期（不代表职务核实日期） |
| `name` | 核心必填 | 非空字符串 | 人物主名称（`create` 时必填；与 `title` 别名兼容：若 `changes` 传 `title` 未传 `name`，可明确拒绝或仅认 `name`——明确约定：**人物卡统一使用 `name`，`mem_write(layer="people")` 若误传 `title` 返回清晰纠错提示 `Use 'name' instead of 'title' for people cards.`**） |
| `aliases` | 核心可选 | 字符串列表 | 昵称、常用称呼、IM 登记名、语音转写近音误拼 |
| `disambiguation` | 核心可选 | 字符串 | 同名区分线索（如机构/项目角色辨识） |
| `org` | 核心可选 | 字符串 | 所属组织/公司/团队 |
| `role` | 核心可选 | 字符串 | 职务或协作角色 |
| `relationship` | 核心可选 | 字符串 | 关系类型（建议值：`colleague` / `partner` / `client` / `mentor` / `friend` / `family` / `other`，不强制死枚举以便泛化） |
| `status` | 核心可选 | 枚举 | `unverified`（默认）\| `verified` \| `inactive` |
| `identity_verified_as_of` | 核心可选 | `YYYY-MM-DD` | 职务/身份最近一次核实日期 |
| `last_contact_at` | 核心可选 | `YYYY-MM-DD` | 最近一次有效互动日期 |
| `visibility` | 核心可选 | 枚举 | `private`（默认）\| `shareable` |
| `tags` | 核心可选 | 字符串列表 | 自定义标签 |
| `body` / `replace` | 核心可选 | 字符串 / 替换对象 | 正文协作背景、带来源历史记录、`<private>` 私密判断 |
| 扩展字段 | 配置白名单 | `[people].allowed_extra_fields` | 如政企 B2B 可按需配置 `relation_tier`, `our_owner` |

- **职责边界约束（写入 MCP `instructions` 与生成规则）**：
  - 人物卡只保存身份、称呼消歧、协作背景与带来源的历史互动；**当前项目待办、合同条款与审批状态归对应项目 L0/L1**，严禁双写。
  - 对话中随口提及但缺少明确依据的人物不静默建空卡，仅在回复末尾提示待确认建议。

#### 5.4.3 人脉检索（`mem_index(layer="people")`）
- 严格遵循 8 键 `IndexEntry`：
  - `id`: `p_xxxxxxxx`
  - `layer`: `"people"`
  - `title`: 由 `name` + `org`/`role` 拼装（如 `"示例人物（示例机构｜技术负责人）"`，缺项自动省略）
  - `status_summary`: `status`（`verified` / `unverified` / `inactive`）
  - `business_fact_as_of`: `identity_verified_as_of`
  - `updated`: `updated`
  - `version`: 内容 SHA-256 截断版本
  - `snippet`: 优先展示命中的 `aliases`/`disambiguation` 线索或脱敏正文（自动剥离 `<private>` 与凭据）
- 加权打分：`name`（400）> `aliases`（320，保证昵称与转写近音高命中）> `disambiguation`/`org`/`role`/`tags`（180）> 正文（50），加完整短语奖励。
- 支持前缀过滤：`org:<值>`、`role:<值>`、`status:<值>`、`tag:<值>`。
- 活跃与 `inactive` 检索策略：
  - 空查询（无关键词且无 `status:` 前缀）默认排除 `inactive`，按 `verified` 优先于 `unverified`、再按 `updated` 降序分页；
  - 显式传入 `status:inactive` 时精准返回 `inactive` 人物卡；
  - 非空关键词查询（未指定 `status:` 时）允许命中 `inactive` 人物卡但降低排序权重，确保用户随时可找回并重新激活历史联系人。

#### 5.4.4 “人 ↔ 事”关联与隔离感知动态反链
1. **事卡引用人物**：
   - 在 `CORE_WRITABLE_FIELDS` 中为 `L0/L1/L2` 新增可选字段 `people: list[str]`（每项必须匹配 `^p_[a-f0-9]+$`，自动去重保序）。
   - **防卡死增量校验原则**：
     - 当 `people_access == "none"` 时，若本次 `changes` 显式传入 `people` 字段，拒绝返回 `INVALID_ARGUMENT`（提示先开启 `people_access`）；但若本次 `changes` 未触碰 `people`（仅改正文/其他字段），保留磁盘原有值、不阻塞更新。
     - 当 `people_access != "none"` 且本次 `changes` 显式修改 `people` 列表时，**仅对本次新加入的 `p_xxxx`（`new_ids - existing_ids`）校验目标存在于 `<MEMORY_HOME>/people/`**（不存在则拒绝返回 `INVALID_ARGUMENT`）；允许保留或移除已被软删的旧 `p_xxxx`，避免某个人脉被删后导致关联事卡无法编辑。
   - 事卡正文同样支持 `[[p_xxxx]]`（解析时忽略围栏代码块）。
2. **动态反链与读取契约（`mem_read(id="p_xxxx")`）**：
   - `mem_read(id="p_xxxx")` 与业务卡保持一致的预算安全与防外泄契约：完整支持 `outline` / `section` / `full` 自动降级与章节行号（1-based 正文相对）、返回 `visibility`、`has_private_blocks`、`private_line_ranges` 与 `DATA_BOUNDARY_NOTICE`；`related_cards`、`related_cards_total` 与 `related_people` 在三种 `mode` 下均稳定返回。
   - 读取人脉卡时，服务端扫描当前 `SessionCapabilities.allowed_spaces` 内的所有卡片（复用 `ScanIndexBackend` 缓存，毫秒级开销），提取 `frontmatter.people` 包含该 `p_xxxx` 或正文含 `[[p_xxxx]]`（兼容 `[[p_xxxx|别名]]`、`[[p_xxxx#节]]` 与 `cards.py` 一致）的卡片。
   - **单卡容错隔离**：反链扫描过程中若某个空间内存在个别损坏文件（如非 UTF-8 或非法 frontmatter），容错跳过该单卡并向 `stderr` 记录 `[WARN]`，绝不因某张坏卡导致人脉读取整体失败。
   - 排序：活跃卡优先，其次按 `updated` 降序，默认最多返回 20 条，并返回 `related_cards_total`（仅统计当前 `allowed_spaces` 内的命中总数，**零跨空间泄露**）。
   - 返回格式：
     - `normal` 模式：`{"id": "m_101a", "layer": "L0", "title": "...", "status_summary": "active", "business_fact_as_of": "...", "updated": "..."}`（不含 `space_id`，与单空间习惯一致）；
     - `hub` 模式：`{"id": "proj-alpha/m_101a", "space_id": "proj-alpha", "layer": "L0", "title": "...", "status_summary": "active", "business_fact_as_of": "...", "updated": "..."}`。
   - 同时扫描 `<MEMORY_HOME>/people/` 内其他人物卡或本卡正文的 `[[p_yyyy]]`，返回 `related_people: list[str]`（1-hop 人物互链）。
3. **事卡读出人物引用（`mem_read` 业务卡）**：
   - 当 `people_access != "none"` 时，业务卡的 `mem_read` 返回体附带 `referenced_people: list[str]`（合并 `frontmatter.people` 与正文合法 `[[p_xxxx]]`，且仅列出当前人脉库中实际存在的 `p_xxxx`），方便 Agent 直接跳转 `mem_read("p_xxxx")`。

#### 5.4.5 权限与配置契约（`config.toml`）
所有新增配置项均为**可选**，缺失时取保守默认值，100% 兼容 V1.3–V1.6：

```toml
read_only = false

[profile]
read_only = true

# V1.7 新增（可选，缺省 read_only = true, allowed_extra_fields = []）
[people]
read_only = true
allowed_extra_fields = []

# V1.7 新增（可选，缺省 read_only = true）
[digest]
read_only = true

[[bindings]]
workspace = "/path/to/repo"
space_id = "work"
read_only = false
# V1.7 新增（均可选，缺省保持保守向后兼容）
people_access = "none"         # "none" | "read_only" | "read_write"
# 以下 3 项仅在执行 `memdock hub --attach` 后写入（hub_clients 非空即代表已附加）
# hub_clients = ["antigravity"]
# hub_allowed_spaces = ["*"]
# hub_exclude_spaces = []
```

- **CLI 开关与写入闸门交互规则**：
  - `memdock init` 与 `memdock bind` 新增可选 `--people-access {none,read_only,read_write}`（默认 `none`）；`memdock init` 幂等快路径（`already_bound`）须比对 `people_access` 一致性，且 `--allow-update` 未显式传入 `--people-access` 时保留既有值而非重置为 `"none"`。
  - 在 `normal` 会话中写入 `people` 须同时满足四个条件：`not config.read_only` AND `not binding.read_only`（工作区切只读即全面止写）AND `not config.people.read_only` AND `binding.people_access == "read_write"`，且通过宿主审批。
  - **Antigravity 写审批钩子（`mem_write_gate.py`）**：
    - 扩展 `--mode` 支持 `normal | profile_curation | hub`（`hub` 模式下校验 `expected_server`、跳过 `[[bindings]]` 查表）。
    - 检测目标是否属于跨空间全局实体时，必须**同时检查** `layer in {"people", "digest", "profile"}` **或** `id` 以 `"p_"` / `"d_"` 开头 / 等于 `"user_profile"`（防止 `update`/`delete` 省略 `layer` 绕过审批）。
    - 在 `ask_delete_only` 与 `ask_all` 策略下，对上述全局实体的 `create`/`update`/`delete` **一律返回 Antigravity 协议标准决策 `"force_ask"`**（仅显式 `auto` 放行），防止静默修改全局通讯录或全局摘要。
- **共享空间一致性校验**：多个工作区共享同一 `external` `space_id` 时，`people_access` 与 `hub_clients`/`hub_allowed_spaces`/`hub_exclude_spaces` 均可按工作区独立设置，不纳入 `_space_settings_signature` 冲突校验。
- **`config.toml` 无损重写硬约束（`bind.py`）**：`_render_config_toml()` 与 `bind_workspace()` 在写入或更新任意绑定时，必须**无损透传保留**既有 `[people]`（`read_only`、`allowed_extra_fields`）、`[digest]`（`read_only`）以及所有既有 `[[bindings]]` 的 `people_access`、`hub_clients`、`hub_allowed_spaces`、`hub_exclude_spaces`，严禁因新绑定某项目而静默抹除既有 V1.7 配置。
- **保留 `space_id` 黑名单（防与全局实体碰撞）**：在 `bind.py` / `cli.py` 新建绑定时禁止使用 `private`、`people`、`digest`、`profile` 作为新 `space_id`，且 `cli.py` 的 `_derive_space_id()` 自动推导目录名时将这 4 个保留名预置入 `used_ids` 自动加后缀避让（`load_config()` 对历史已存在的旧配置仅保留既有 `private` 限制，保持向后兼容）。
- **被拒绝访问时的错误语义**：在 `normal` 会话中 `people_access == "none"` 时，调用 `mem_index(layer="people")`、`mem_read("p_xxxx")` 或 `mem_write(layer="people")` 统一返回 `NOT_FOUND`（或对 `layer="people"` 返回 `INVALID_ARGUMENT` 提示未启用——明确规定：**`mem_read("p_xxxx")` 返回 `NOT_FOUND`（不泄露该人是否存在），`mem_index(layer="people")` 与 `mem_write(layer="people")` 返回 `READ_ONLY` / `INVALID_ARGUMENT` 提示 `People access is disabled for this workspace (people_access='none').`**，兼顾防探测与可调试性）。

---

### 5.5 历史记忆与多工具导入增强（`migrate.py` + `cli.py`）

保持**源目录/文件严格只读、`--dry-run` 零写入、凭据扫描默认跳过（`--allow-secrets` 逃生阀）、加 `FileLock`、异常原子回滚**五大安全纪律，在 `memdock import` 上做三项核心扩展：

#### 5.5.1 新增 `--from` 格式适配器（纯标准库）

| `--from` 值 | 输入形态 | 目标位置 | 核心转换规则 |
| --- | --- | --- | --- |
| `people-markdown` | 人物 Markdown 目录（或单文件） | `<MEMORY_HOME>/people/` | 自动跳过模板文件（如文件名含 `template`/`模板` 或 `status: 模板`）与纯索引表；兼容自由 Markdown 与既有 5 字段 frontmatter；从 `title`/一级标题/文件名提取 `name`，识别常见中英文键（如“职务/角色”“所属组织”“称呼/别名”）映射到 `role`/`org`/`aliases`；未识别正文完整保留；默认 `status: unverified`、`visibility: private`。 |
| `people-csv` | CSV 联系人文件（自动探测 UTF-8 / UTF-8-SIG / GB18030） | `<MEMORY_HOME>/people/` | 按中英文别名表映射标准列（`name/姓名`、`aliases/别名/称呼`、`org/组织/公司`、`role/职务/角色`、`relationship/关系`、`tags/标签`、`status/状态`、`identity_verified_as_of/核验日期`、`notes/备注`）；其余未知列以无损键值对列表写入正文，绝不丢数据。 |
| `notion` | Notion 导出的 Markdown 目录 | 目标空间 `L1` 或 `L2` | 剥离文件名与标题末尾 Notion 32 位十六进制 ID 后缀（如 `笔记名称 4a8f...3e12.md`），归一化清理内部相对链接，其余复用 `markdown` 管道。 |
| `json` | 通用 JSON（列表或 `{items/memories: [...]}`）或 JSONL 文件 | 目标空间 `L1` 或 `L2` | 每条记录识别 `title`/`summary`、`content`/`text`/`memory`/`body`、`tags`、`created_at`/`updated_at`/`date`，无标题时取正文首句截断，每条落盘为标准 Markdown 卡片。 |
| `memory-file` | 单个大 Markdown 文件（如 `MEMORY.md` / `CLAUDE.md`） | 目标空间 `L1` 或 `L2` | 按顶层标题（`#` 或 `##`，可配置 `--split-level`，默认自动选首个有效标题级别）拆分为多张独立卡片，无标题序言作为首卡或跳过空段。 |

- **CLI 参数与单文件输入契约**：
  - `--from people-markdown` 与 `--from people-csv` 直接写入 `<MEMORY_HOME>/people/`（加 `private/locks/people.lock`），**无需且禁止传入 `--space-id` 或 `--link-people`**（误传返回 `INVALID_ARGUMENT`）。
  - `--source` 校验针对 `people-markdown`、`people-csv`、`json`、`memory-file` 放宽为支持**单文件或目录**（`people-csv`、`memory-file`、`json` 接受单文件，必要时 `json` 亦可接受目录）。
- **人脉导入防重机制**：对 `people-markdown` 与 `people-csv`，导入前扫描现有 `people/` 建立 `(norm(name), norm(org))` 与 `norm(name)` 索引；同 `name` + 同 `org`（或同源指纹）视作重复跳过并报告；同 `name` 不同 `org` 自动附加 `disambiguation` 提示并在报告中列为 `potential_duplicates`。

#### 5.5.2 自动挂载人↔事引用（`--link-people`）
- 适用于所有非 legacy 的业务卡片导入（`markdown`、`obsidian`、`notion`、`memory-file`、`json`）。
- **保持 `stage_legacy_memory()` 100% 原样契约**：`--from legacy` 仍为一次性空目录暂存迁移路径（保留既有 10 键返回值与非空目录拒绝语义，确保 `tests/test_migrate_and_benchmark.py` 零改动全通过）；在 `--from legacy` 传 `--link-people` 或 `--update-existing` 时返回 `INVALID_ARGUMENT` 并提示改用 `--from markdown`。
- 导入规划阶段读取 `<MEMORY_HOME>/people/` 构建 `名称/别名 -> [p_xxxx, ...]` 映射表。
- 扫描每张待导入业务卡片正文中的 `[[目标]]`（排除围栏代码块及已有 `m_xxxx`/`p_xxxx`）：
  - **恰好唯一命中 1 个 `p_xxxx`**：自动将该 `p_xxxx` 加入业务卡片 frontmatter 的 `people` 列表（保持原正文 `[[名称]]` 可读性，不做破坏性全文替换）；
  - **命中 ≥2 个同名人物**：**绝不猜测**，记入导入报告 `ambiguous_people_links: [{"source": ..., "mention": ..., "candidates": [...]}]` 供人工决策；
  - **0 命中**：忽略（可能是普通笔记双链）。

#### 5.5.3 源指纹幂等增量导入
- 适用于 `markdown`、`obsidian`、`notion`、`memory-file`、`json`、`people-markdown`、`people-csv`（不改变 `stage_legacy_memory()` 的旧暂存行为）。
- 所有导入产出的卡片在 frontmatter 写入两条溯源字段（零本机绝对路径泄露）：
  - `imported_from`：相对于源根目录的 POSIX 路径（如 `notes/arch.md`），单文件/CSV/JSON 附加逻辑条目键（如 `contacts.csv#row-12` 或 `MEMORY.md#sec-3`）；
  - `imported_source_hash`：源条目规范化 LF 字节的 SHA-256 前 16 位十六进制。
- **字段受保护策略**：`imported_from` 与 `imported_source_hash` 列入 **`FORBIDDEN_SYSTEM_FIELDS`**（仅由 `migrate.py` 离线写入，`MemoryWriter` 在常规更新时原样保留磁盘既有值、禁止 Agent 通过 `mem_write` 篡改），确保幂等追踪不被破坏。
- 重复执行 `memdock import` 时默认采用**幂等增量策略**：
  - `imported_from` 匹配且 `imported_source_hash` 相同 → 跳过，计入 `skipped_unchanged`；
  - `imported_from` 匹配但 `imported_source_hash` 不同 → 默认**不静默覆盖**（保护用户/Agent 在 MemDock 中已编辑的内容），计入 `changed_sources` 清单；
  - 仅当用户显式传入 `--update-existing` 时执行受保护原地替换：**在目标空间全层（或 `people/` 全目录）定位匹配 `imported_from` 的既有卡片原路径，原地更新该文件（绝不按新 `--target-layer` 在另一层写出同 `id` 副本造成 `DUPLICATE_ID`），保留既有不可变 `id`，先将旧卡完整字节原子备份至 `private/backups/`，再以新源文件渲染内容替换并更新 `imported_source_hash`**（`--dry-run` 同步预告将被更新的文件清单）；
  - 未见过 → 正常导入新卡。
- 对无结构历史材料（如长聊天记录导出），在 `docs/MANUAL.md` / `docs/INSTALL_FOR_AGENTS.md` 提供标准 **Agent 辅助提炼迁移指南**，引导宿主 Agent 读取原始文件后通过带审批的 `mem_write` 入库。

---

### 5.6 离线运维与恢复对齐（`admin.py` & `bind.py`）

- **`memdock doctor`**：扩展报告项，增加 `people_read_only`、`digest_read_only`、`people_count`、`digest_count`、`people_duplicate_ids` / `digest_duplicate_ids` 校验（任一重复 ID 均将 `healthy` 置为 `false`）。
- **`memdock trash list|restore` & `memdock backups list|restore`（对齐既有 `.meta.json` sidecar 架构）**：
  - `people/` 与 `user/digest/` 的软删沿用既有 `<trash_file>.md` + `<trash_file>.meta.json` sidecar 机制，在 `.meta.json` 中新增可选字段 `entity_kind`（`"space"` | `"people"` | `"digest"`，缺失时默认 `"space"` 保持 100% 向后兼容）；当 `entity_kind` 为 `"people"` 或 `"digest"` 时，`rel_path` 仅允许单段安全文件名（`p_<hex>.md` / `d_<hex>.md`），不走 `MANAGED_DIR_TO_LAYER` 校验。
  - `restore_trash()` 根据 `.meta.json` 的 `entity_kind` 分派目标根目录（`people/` 或 `user/digest/`）、加对应排他锁（`private/locks/people.lock` 或 `private/locks/digest.lock`），并在原子写回后调用对应实体解析器验证（校验失败自动回滚）。
  - `backups restore` 新增可选 `--target-kind space|people|digest`（默认 `space`，保持旧命令 100% 兼容）；当为 `people` 或 `digest` 时无需传 `--space-id`，`--rel-path` 校验为单段 `p_<hex>.md` / `d_<hex>.md`，加 `people.lock` / `digest.lock` 并用对应实体解析器做写后验证。
- **`memdock verify`**：保持对所有 `[[bindings]]` 的校验；当某绑定 `hub_clients` 非空时，逐个核验对应客户端的附加只读 Hub 配置（含 `--mode hub`、`--hub-read-only`、`hub_allowed_spaces`/`hub_exclude_spaces` 对齐；Antigravity 校验 `mcp_config.json` 键集合 `[slug, "hub"]` 与 `hooks.json` 中的 `--allow-read-only-server memory-hub-<slug>_hub`）。

---

## 6. 分阶段交付里程碑（Phased Delivery）

为控制单次变更规模、降低回归风险并尽早交付可用价值，V1.7 按两个连续里程碑实施与验收：

- **里程碑 M1（核心体验闭环）**：
  1. `SessionCapabilities` 统一权限对象（含 `normal` 路径 Pin 防共享空间提权、`--hub-read-only` 降级）+ `config.toml` 无损扩展（`[people]`、`[digest]`、`people_access`、`hub_clients`/`hub_allowed_spaces`/`hub_exclude_spaces`、保留新 `space_id` 校验与自动避让）。
  2. `mode="hub"` 总控服务（含 `--allowed-spaces "*"`、`--exclude-spaces`、`--hub-read-only`、复合 ID `space/m_xxxx`、开局 `profile_entry` + `digest_entry`）及 `memdock hub` CLI（独立工作区 / `--attach` 含 Antigravity 单插件 hook 兼容 / `--global-snippet` 默认只读）。
  3. `user/digest/` 全局摘要 CRUD + `people/` 人脉 CRUD、别名/消歧加权检索、隔离感知动态反链（含单卡容错与新增 `people` 校验）。
  4. 离线 CLI `memdock overview`、`memdock dream-audit` 与 `admin.py`（`doctor` / `trash` / `backups` / `verify`）全对齐 + 中英双语规则模板与文档。
- **里程碑 M2（多源历史迁移与导入增强）**：
  1. `memdock import` 新增 `--from people-markdown | people-csv | notion | json | memory-file`。
  2. `--link-people` 确定性唯一匹配与同名歧义报告。
  3. 源指纹（`imported_from` / `imported_source_hash`，受 `FORBIDDEN_SYSTEM_FIELDS` 保护）幂等增量导入与 `--update-existing`（保留原 ID + 写前备份）+ Agent 辅助迁移指南。

---

## 7. 测试与验收门禁设计

沿用沙箱隔离测试规范（`tmp_path`，零触碰真实 `~/.memdock`），需覆盖：
1. **权限与隔离回归**：`normal` 默认 `people_access="none"` 拒访（且回退兼容历史空间内 `p_*`/`d_*` 卡）；共享 `space_id` 的两工作区配不同 `people_access` 互不提权；`normal` 开启 `people_access` 时 `mem_read("p_xxxx")` 反链严格不含其他空间卡片、也不泄露计数；`hub` 与 `--hub-read-only` 拒写返回 `READ_ONLY`；`hub --exclude-spaces` 严格屏蔽排除空间；`bind.py` 执行 `memdock init`/`--allow-update` 绝不抹除既有 `[people]`/`[digest]`/`people_access`/`hub_clients` 与附加 Hub 配置。
2. **非项目与总控闭环**：`hub` 无 `--workspace` 且无 MCP `roots` 启动成功；空库自动引导 `config.toml` 并支持 `allowed_spaces="*"`；空查询 `mem_index` 同时返回活跃 `L0` + `profile_entry` + `digest_entry`；复合 ID `space/m_xxxx` 读写与非法/越权空间返回统一 `NOT_FOUND`；Antigravity `--attach` 单插件双服务（`memory-hub-<slug>_hub`）与 `mem_write_gate.py` 省略 `layer` 仍触发 `"force_ask"` 防绕过。
3. **人脉与摘要全流程**：`people` 与 `digest` 创建/更新/软删/`.meta.json` `entity_kind` 回收站恢复/备份恢复、`aliases`/`disambiguation` 加权检索与 `status:inactive` 找回、密钥拦截 `SECRET_DETECTED`（零回显）、`<private>` 块脱敏、`in_repo` 模式下强制外置且重叠校验拒越界；被删人脉不阻塞旧事卡正文更新；单张损坏业务卡不阻塞 `hub` 跨空间检索与人脉反链读取。
4. **做梦底座与离线 CLI**：`memdock overview`（含 `--write-catalog` 脱敏）、`memdock dream-audit`（近期变更、过期 `review_due`、停滞 L0、未核验人脉、断链、重复标题，确认全程只读零修改）。
5. **多源导入增强（M2）**：`people-markdown`、`people-csv`（含 UTF-8-SIG/GB18030）、`notion`、`json`、`memory-file`、`--link-people`（唯一命中自动挂载 + 同名歧义报告不乱猜）、幂等增量重复导入、`--update-existing` 保留原 ID 与写前备份、`FORBIDDEN_SYSTEM_FIELDS` 防篡改、凭据文件跳过与失败回滚。
6. **兼容性与卫生门禁**：全部既有 141 项测试（含 `stage_legacy_memory` 契约）100% 通过；`test_repo_hygiene.py` 与 `test_bundled_sync.py` 通过。

---

## 8. 留给实现者的决定（What's Left to the Builder）

以下实现细节交由后续实现计划与编码阶段自主择优，不阻塞设计定稿：
- 新增代码的具体模块拆分（如新建 `src/memdock/people.py`、`src/memdock/digest.py`、`src/memdock/capabilities.py` 或合并到现有模块）。
- `people/` 与 `user/digest/` 的 `mtime` 缓存具体数据结构与失效细节。
- `memdock overview` 与 `memdock dream-audit` 人类可读终端输出的排版风格（JSON 字段契约须稳定）。
- `people-csv` 列名自动识别词典与编码探测降级顺序（至少覆盖 `utf-8`、`utf-8-sig`、`gb18030`）。
- `templates/` 中 `hub` 插件参考模板与中英双语规则文案措辞。
