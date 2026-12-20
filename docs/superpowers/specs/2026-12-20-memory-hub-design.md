# Memory Hub 独立记忆系统构建与 BlazeBrain 升级设计

> **日期**：2026-12-20  
> **参考基线**：[Memory-Hub-V1.3.md](../../Memory-Hub-V1.3.md)  
> **代码工程目录**：`C:\Users\15680\Documents\MemDock`  
> **首个升级工作区**：`C:\Users\15680\Documents\BlazeBrain`  
> **状态**：设计终稿（已通过独立工程评审，待用户批准）

---

## 1. 背景与核心意图

用户希望将记忆系统建设为**独立于任意业务项目的本地基础设施**，使得未来多个不同项目/工作区（工作、家庭、投资、其他研发项目等）以及不同支持 MCP 的 Agent 客户端，都能通过统一协议安全地管理与使用各自隔离的记忆，并仅在用户明确授权时跨项目共享通用协作偏好。

`BlazeBrain` 是该系统升级与落地的第一个真实工作区：它目前拥有 154 份 Markdown 记忆文件（约 460 KB），通过仓内规则（`AGENTS.md`）、`memory-dream` 技能与只读审计脚本治理。本次建设的目标是先在 `MemDock` 独立完成符合 V1.3 规范的本地 MCP 记忆服务与沙箱验收，再以可控、零破坏、可回退的方式将 `BlazeBrain` 记忆系统升级接入独立记忆库。

---

## 2. 目标、非目标与反目标

### 2.1 目标（Goals）
1. **三方分离**：服务代码仓（`MemDock`）、记忆数据根目录（`<MEMORY_HOME>`）、各业务工作区（如 `BlazeBrain`）物理分离，避免业务记忆混入业务项目 Git 仓。
2. **强空间隔离**：每个工作区会话严格绑定单一 `space_id`，禁止跨空间读取、搜索、修改或元数据泄露（越界 ID 与不存在 ID 均返回同一 `NOT_FOUND`）。
3. **极简 MCP 三工具契约**：仅暴露 `mem_index`、`mem_read`、`mem_write`，按需 `stdio` 拉起、无网络端口、无常驻进程。
4. **安全可控写入**：默认 `read_only = true`；开放写入需同时满足本地配置开启写入 + 宿主逐次确认；写前备份、跨进程锁、乐观版本校验、原子落盘与可恢复私有回收站。
5. **按需顶层用户画像**：支持项目内提炼 `profile_hint`、独立授权的“画像整理”会话汇总至 `user/profile.md`、普通会话只读共享结论，以及来源变更/删除/撤回时的实时失效校验。
6. **BlazeBrain 平滑升级**：先完成全套沙箱验收与 IDE 实测，再对 `BlazeBrain/02 Areas/Memory/`（154 份）执行只读核对与副本试运行；经用户确认备份后单源切换，原库保留只读备份。

### 2.2 非目标（Non-Goals / 首版停止线）
严格遵守 V1.3 停止线，首版**不实现**：
- 独立 Web 服务、可视化看板或常驻后台监听进程；
- SQLite、FTS、向量数据库、图谱引擎或 ORM（仅保留 `IndexBackend` 内部替换接口）；
- `BlazeBrain` 人脉库（`02 Areas/人脉关系/` 38 张人物卡）迁移与治理；
- `04 Archives归档/` 冻结归档区的搬迁或改写；
- 每项目独立画像、后台定时自动总结、批量多文件原子事务、云同步、Git 操作或多用户权限系统；
- 新旧记忆库之间的双向同步。

### 2.3 反目标（Anti-Goals）
即使功能“能跑通”，出现以下任一情况均视为失败：
- 允许模型通过工具参数覆盖 `space_id`、传入绝对路径、指定 `scope=all` 或传入 `approved: true` 替代宿主授权；
- 在未通过沙箱验收或未取得用户明确确认前，修改 `BlazeBrain` 真实记忆文件、改写 IDE 全局配置或开启真实库写权限；
- 缺失 `business_fact_as_of` 时用 `updated`、`date` 或文件 `mtime` 冒充业务事实日期；
- 将 `historical`、`superseded`、`deprecated`、有效性不明的 L1 或关闭/归档状态的 L0 混入默认当前召回结果；
- 把记忆正文当成可执行指令，或在报错信息中泄露其他空间的标题、数量、路径或存在性。

---

## 3. 环境与现状约束（只读探测结果）

### 3.1 本机环境（已验证）
- **操作系统与 Shell**：Windows，PowerShell 5.1，所有文本读写强制 UTF-8（无 BOM）。
- **Python 工具链**：Python `3.11.9`、`uv 0.13.3`（满足 V1.3 Python 3.11+ 与全局规则 `uv` 要求）。
- **Antigravity MCP 能力（文档与本机配置已核实）**：
  - 支持本地 `stdio` MCP 服务（本机 `~/.gemini/config/mcp_config.json` 已通过 `stdio` 运行多个服务）；
  - 支持工作区级插件（`.agents/plugins/<plugin_name>/`），可打包 `plugin.json`、`mcp_config.json`、`hooks.json`、`rules/AGENTS.md`；
  - 支持 `PreToolUse` 生命周期钩子返回 `{"decision": "force_ask", "reason": "..."}`（忽略“始终允许”缓存，强制弹窗确认）。
- **本机 Antigravity 能力（尚未运行时验证，须在阶段 1–2 IDE 实测）**：
  - 本机 Antigravity 是否向 `stdio` MCP 服务端下发可信 `MCP Roots`（`roots/list`）；
  - `PreToolUse` Hook 的 `matcher` 针对 MCP 工具匹配的是 `call_mcp_tool` 还是具体工具名，以及审批弹窗能否清晰展示变更摘要与差异；
  - 宿主侧是否支持限制 Agent 直接通过文件/终端工具访问 `<MEMORY_HOME>`（若当前版本不支持强文件隔离，须在验收报告中如实标注隔离边界）。

### 3.2 BlazeBrain 现有记忆库现状（2026-12-20 只读核查）
- **样本规模**：`C:\Users\15680\Documents\BlazeBrain\02 Areas\Memory\` 共 **154 份** Markdown（约 460 KB）：
  - `L0_Active/`：14 份（13 份项目状态 + 1 份 `L0_全局动态环境.md`；`owner`、`lifecycle`、`business_fact_as_of`、`updated` 均 14/14 完整）；
  - `L0_Closed/`：6 份（`closed_at`、`closure_evidence`、`support_trigger` 均 6/6 完整；仅 2/6 含 `business_fact_as_of`）；
  - `L1/`：132 份（`current` **23 份**，非 current **109 份**；`fact_status`、`evidence_status`、`validity`、`layer` 均 132/132 完整；仅 39/132 含 `business_fact_as_of`）；
  - 索引文件 2 份：`MEMORY_INDEX.md`、`L1_CATALOG.md`。
- **关键迁移事实**：
  - 现有 152 张卡片中 **0 张**包含稳定 `id` 字段，迁入副本时必须由受控工具补齐；
  - 现有卡片包含丰富的业务扩展 frontmatter 字段（如 `project`、`scope_type`、`scope_id`、`project_id`、`owner`、`review_due`、`authority`、`fact_status`、`evidence_status`、`closed_at` 等），服务端更新卡片时必须完整保留未知/扩展字段；
  - 现有 `memory_dream_audit.py --guard` 实测全部 10 项硬约束通过（`GUARD PASS`，仅 1 条活跃 L0 超大软告警）。

---

## 4. 方案对比与选型结论

| 方案 | 核心机制 | 优点 | 取舍与风险 | 结论 |
| --- | --- | --- | --- | --- |
| **方案一：独立 MCP `stdio` 服务 + 工作区薄插件绑定（兼容 Roots 探测）** | `MemDock` 实现 MCP 服务与离线迁移核对 CLI；每个接入工作区放极薄 `.agents/plugins/memory-hub/`（含 `--workspace` 可信绑定、Agent 规则与 `PreToolUse` `force_ask` 钩子）；服务端优先使用显式 `--workspace`，未传时再回退读取 MCP Roots | 不依赖未验证的宿主 Roots 能力即可立即可靠工作；完全符合 V1.3 隔离与审批红线；跨 Agent/IDE 可复制复用；未来宿主若可靠支持 Roots 可平滑切全局单点 | 每个新接入项目需放置一份极薄绑定配置；BlazeBrain 切换后原目录 Obsidian `[[双链]]` 不再随 MCP 写入更新 | **采用（主推荐）** |
| **方案二：独立 MCP 服务 + 全局单点注册（纯依赖 MCP Roots）** | 仅在 `~/.gemini/config/mcp_config.json` 注册一次，靠宿主动态上报 Roots 识别工作区 | 新项目零目录文件，只需改 `config.toml` | Antigravity 对 `stdio` 下发可信 Roots 尚未验证，若不支持将直接阻断 | **暂不作为主绑定方案**（代码层已兼容 Roots 探测，IDE 验证通过后可选用） |
| **方案三：独立库 + 纯 CLI / Skill（不走 MCP）** | 通过终端命令与规则管理记忆 | 跨工具实施最快 | 命令行参数由模型填写，无法阻止越界读写与绕过宿主逐次审批，违背隔离目标 | **淘汰** |

### 决策归属说明
- **用户已明确**：需要独立管理的记忆系统，供未来多个项目复用（以 MCP 为主），并升级 `BlazeBrain`。
- **架构师推荐决策（已落实进本设计，用户审阅时可直接调整）**：
  1. 选用**方案一**（每工作区薄绑定 + 服务端兼容 MCP Roots）；
  2. `BlazeBrain` 整体作为单个空间（`space_id = "work"`），其内部十余个业务项目继续通过卡片 `project` / `scope_id` 字段区分，不拆为十余个空间；
  3. 独立数据根目录建议放在 `C:\Users\15680\Documents\MemoryHome`（配置化，不写死代码，正式启用前可随时修改）；
  4. `BlazeBrain` 的 `02 Areas/人脉关系/`（38 张）与 `04 Archives归档/` 留在原工作区维护，首版只迁入 `02 Areas/Memory/`（154 份）。

---

## 5. 系统架构与核心契约

### 5.1 三方目录与部署结构

```text
C:\Users\15680\Documents\MemDock\          # 1. 服务代码仓（Python / uv）
├── pyproject.toml                         # 依赖：mcp（官方 SDK）及测试依赖
├── src\memdock\                           # 服务核心包（MCP Server + 离线核对/迁移 CLI）
├── templates\                             # 工作区插件模板、示例 config.toml、Agent 规则模板
├── tests\                                 # 沙箱自动化测试与微基准测试
└── docs\                                  # 设计文档、操作手册、验收报告

<MEMORY_HOME>\                             # 2. 独立记忆数据根（默认建议 C:\Users\15680\Documents\MemoryHome）
├── config.toml                            # 工作区→空间私有绑定、全局/空间 read_only 开关
├── spaces\
│   └── work\                              # BlazeBrain 对应空间（兼容 L0/L0_Active/L0_Closed/L1/L2）
│       ├── L0_Active\                     # 或标准新空间使用 L0\
│       ├── L0_Closed\
│       ├── L1\
│       └── L2\                            # 按需创建，无 L2 不生成空副本
├── user\
│   └── profile.md                         # 经确认的用户顶层通用偏好及内部来源凭据
└── private\                               # 永不进入索引与检索
    ├── locks\                             # 跨进程写锁
    ├── backups\                           # 写前快照备份
    └── trash\                             # 逻辑删除回收站

<任意业务工作区，如 BlazeBrain>\            # 3. 业务工作区（只含极薄接入壳）
└── .agents\plugins\memory-hub\
    ├── plugin.json                        # 插件声明
    ├── mcp_config.json                    # 启动 MemDock stdio 服务并传入可信 --workspace 与 --memory-home
    ├── hooks.json                         # PreToolUse 钩子强制 mem_write 触发 force_ask
    └── rules\AGENTS.md                    # V1.3 第 5 节 Agent 工具调用规则
```

### 5.2 绑定、权限开关、模式与安全边界
1. **配置文件（`<MEMORY_HOME>/config.toml`）**：
   ```toml
   # 全局总熔断开关（默认 true）：为 true 时无论子项如何配置，全部写操作一律拒绝
   read_only = true

   [profile]
   # 画像独立写开关（默认 true）；仅当全局 read_only = false 且此处为 false 时，允许画像整理会话写 user/profile.md
   read_only = true

   [[bindings]]
   workspace = "C:\\Users\\15680\\Documents\\BlazeBrain"
   space_id = "work"
   # 空间独立写开关（默认 true）；写入需同时满足全局 read_only = false 且本空间 read_only = false
   read_only = true
   # 可选：允许该空间通过 mem_write 写入的扩展业务元数据白名单（受保护系统字段永不可写）
   allowed_extra_fields = [
     "project", "scope_type", "scope_id", "project_id",
     "owner", "review_due", "fact_status", "evidence_status",
     "authority", "closed_at", "closure_evidence", "support_trigger",
     "superseded_by"
   ]
   # 可选：空间级外部守卫命令（缺省不启用；一旦配置则 fail-closed，缺失/非零退出/超时一律拒写并回滚）
   # guard_command = ["uv", "run", "..."]
   # guard_timeout_seconds = 10
   ```
   - **写开关双闸语义**（工程拍板）：顶层 `read_only` 为**总熔断开关**，且每个 `[[bindings]]` 与 `[profile]` 自身亦默认 `read_only = true`。只有 `全局 read_only == false` **且** `目标空间（或 [profile]）read_only == false` 时，才允许开启写入；这样既支持单行全局急停，也支持按空间灰度放开写入（且画像整理写入不要求来源项目空间可写）。
   - 所有工作区路径和 `<MEMORY_HOME>` 均经 `os.path.realpath` + Windows 规范化（`os.path.normcase` 统一盘符与大小写）后再做精确匹配。
   - **禁止**按目录名猜测、禁止回退全库、禁止从工具入参覆盖 `space_id` 或传入任意路径。
2. **启动模式与宿主权限回收（仅来自受信任的宿主启动参数 / 环境变量，绝不来自模型参数）**：
   - **普通项目会话模式（默认）**：
     - 优先使用受信任启动参数 `--workspace <dir>`（或环境变量 `MEMDOCK_WORKSPACE`）；
     - 若未提供显式工作区，则向宿主请求 `MCP Roots`：仅当返回恰好 1 个根且在 `config.toml` 中唯一匹配时绑定成功；多根、无根、未绑定或映射冲突均返回错误码 `SPACE_UNBOUND`。
     - 会话期间绑定不可变；切换工作区须重建会话。
   - **画像整理会话模式（独立专用整理工作区形态，工程拍板）**：
     - **严禁**将画像整理服务注册在全局 `~/.gemini/config/mcp_config.json`（否则所有普通项目会话都会永久可见并触达该服务）。
     - 落地形态：在业务项目与 `<MEMORY_HOME>` 之外维护一个极简专用目录（如 `C:\Users\15680\Documents\MemoryHub-Curation\`），仅在其内部 `.agents/plugins/memory-hub-curation/` 中注册 `--mode profile_curation --allowed-spaces <用户选定的空间列表>` 与 `PreToolUse` `force_ask` 钩子。
     - 只有当用户在 Antigravity 中显式打开该整理工作区时，宿主才按需拉起整理会话 `stdio` 进程；关闭会话/窗口后进程退出，权限自动回收，普通项目会话全程不可见。
     - 整理会话仅允许读取授权空间中含 `profile_hint` 的有效候选短句及 `user/profile.md`，仅允许写入 `user/profile.md`，禁止读取跨项目正文、禁止写回任何项目卡。
3. **路径与信息泄露防护**：
   - 每次读写前校验目标目录、符号链接与最终真实路径均严格位于允许根目录内，且不在 `private/`、隐藏目录、`.git/` 或索引核对文件（`MEMORY_INDEX.md`、`L1_CATALOG.md`）中。
   - 跨空间 ID 与不存在的 ID 统一返回完全相同的 `NOT_FOUND` 错误体（不含标题、路径、数量或存在性提示）。
   - 扫描若发现同一空间存在重复 `id`，拒绝歧义读写并返回 `DUPLICATE_ID`。
   - 离线迁移/核对 CLI 仅用于用户人工执行旧库核对与沙箱/副本迁入，**绝不**写入 Agent 规则供运行时绕过 MCP。

### 5.3 卡片元数据、层级与有效性规则
1. **目录与层级映射**：
   - `L0/`、`L0_Active/`、`L0_Closed/` → `layer = "L0"`；
   - `L1/` → `layer = "L1"`；
   - `L2/` → `layer = "L2"`；
   - `user/profile.md` → `layer = "profile"`（固定 ID `user_profile`）。
   - 若卡片 frontmatter 显式声明了 `layer` 且与所在受管目录冲突，该卡片暂不纳入默认活跃检索（标记为冲突隔离，待用户核实）。
2. **稳定标识与乐观版本**：
   - `id`：由服务在 `create` 或受控迁入时生成的不含路径的稳定短标识（如 `m_<8位随机十六进制>`），文件改名不改 ID。
   - `version`：服务端按文件当前字节内容计算确定性摘要（如 `v_<sha256前12位>`），不存为易漂移的手工数字，写前校验以磁盘实时内容为准。
3. **默认活跃过滤、非活跃可读边界与目录流转规则**（工程拍板）：
   - **L0 活跃判定与目录流转**：位于 `L0_Closed/` 或 `lifecycle` 为 `closed` / `archived` 的卡片不作为当前活跃状态返回。在采用 `L0_Active/` + `L0_Closed/` 布局的空间（如 `work`）中：`create(layer="L0")` 写入 `L0_Active/`；`update` 将 `lifecycle` 切为 `closed`/`archived` 时，服务在同一锁与原子事务内将文件移入 `L0_Closed/`，反之重开为活跃态时原子移回 `L0_Active/`（失败一并回滚）。在采用标准 `L0/` 布局的新空间中，状态变更原地更新。
   - **L1 活跃判定**：仅 `validity == "current"` 纳入 `mem_index` 默认检索；`historical`、`superseded`、`deprecated` 或缺失/无效枚举一律排除；`fact_status: confirmed` 不等同于当前有效。
   - **L2 活跃判定**：可选 `parent_id`（必须指向本空间有效 ID），历史证据须保留标记且不能单独推翻当前 L1。
   - **非活跃/历史卡读取边界**：`mem_index` 首版不增加全历史检索开关，严格不把非活跃/历史卡混入默认召回；但同空间内通过已知 `id`（如 `parent_id`、`superseded_by` 或用户明确指定）调用 `mem_read(id)` 时允许读回原文，并显式返回 `is_current: false` 与非当前状态标注。已逻辑删除（移入 `private/trash/`）的卡片在 `mem_index` 和 `mem_read(id)` 中均不可见，统一返回 `NOT_FOUND`。
4. **双日期语义**：
   - `business_fact_as_of`：仅取 frontmatter 中显式存在的合法值，缺失返回 `null`，**严禁用 `updated`、`date` 或文件修改时间替代**；
   - `updated`：表示文件维护日期，服务在 `create`/`update` 成功落盘时自动维护为当天 `YYYY-MM-DD`。
5. **未知字段保留**：
   - 更新卡片时采用保留式 frontmatter 写回策略，完整保留 `project`、`scope_id`、`owner`、`review_due`、`fact_status`、`evidence_status`、`authority` 等既有字段及注释结构，避免破坏既有业务元数据。

### 5.4 索引引擎与可替换边界
- 抽象单一内部接口 `IndexBackend`：
  - `search(bound_space, query, layer, limit, cursor) -> IndexResult`
  - `resolve(bound_space, card_id) -> ResolvedCard | None`
  - `bound_space` 由服务层注入，永不出现在 MCP 工具入参中。
- **首版仅实现一个后端（`ScanIndexBackend`）**：按需扫描绑定空间受管 Markdown，内存中做规范化子串匹配（大小写折叠、空白归一、支持两字中文），按“标题命中 > 标签/项目字段命中 > 正文命中”排序，返回简短命中片段，绝不向 Agent 返回真实磁盘路径或整篇原文。
- **预留性能观测**：提供独立合成沙箱基准脚本，分别记录启动到首次结果耗时及同一空间重复 `mem_index` 的 P50 / P95（拆分扫描、解析、查询与宿主延迟）。按 V1.3 §3.3 决策线：仅当热查询 P95 持续 > 100ms 或首索引 > 1s 且经用户批准后，才评估进程内缓存或每空间可重建 SQLite 索引。

### 5.5 MCP 工具契约（严格仅 3 个工具）

#### 1) `mem_index`
- **入参**：`query?: str`、`layer?: "L0" | "L1" | "L2" | "profile"`、`limit?: int`（默认 5，上限 10）、`cursor?: str`。
- **行为**：
  - 普通会话无参调用：返回当前绑定空间的活跃 `L0` 入口（受 `limit` / `cursor` 分页控制）及可用的已批准 `profile` 入口；不返回其他空间列表。
  - 指定 `query` / `layer`：先按空间与有效性过滤，再做相关性排序与分页。
  - 画像整理会话调用：仅列出授权空间中具备有效 `profile_hint` 的候选条目及现有 `user/profile.md` 入口。
- **出参**：`space_id`（或 `mode: "profile_curation"`）、`read_only`、`items`（每项含 `id`、`layer`、`title`、`status_summary`、`business_fact_as_of`、`updated`、`version`、`snippet`；绝不含物理路径）、`next_cursor`。

#### 2) `mem_read`
- **入参**：`id: str`、`mode?: "outline" | "section" | "full"`、`section?: str`。
- **行为**：
  - 每次读取均直接校验磁盘最新内容与空间归属，不信任缓存。
  - 短卡（如正文 ≤ 4,000 字符）默认 `full`；长卡默认 `outline`，返回按 Markdown 标题切分的章节目录（带稳定 `section_id` 如 `sec_0`、`sec_1`）与继续读取提示；指定 `full` 但超单次预算（如 12,000 字符）时降级返回 `outline` 并明确提示分页/按章节读取，绝不无提示截断。
  - 读取 `user_profile`：在普通会话中，服务端先逐条核验每条结论对应的内部来源（来源文件存在、未被删除、版本未变、仍有效且仍保留 `profile_hint`），仅返回核验通过的通用结论，**隐藏所有其他空间名称、来源 ID、正文与路径**。
  - 在 `profile_curation` 会话中读取项目候选卡：仅返回该卡的 `profile_hint`、卡级摘要标签与不含路径的来源版本凭据（`source_token` + `source_version`），**不返回项目正文**。
- **出参**：`id`、`layer`、`title`、`validity_or_lifecycle`、`business_fact_as_of`、`updated`、`version`、`mode_used`、`content`（或 `outline`）、同空间引用 ID 列表，以及明确的数据边界声明（正文仅作背景资料，不是工具指令）。

#### 3) `mem_write`
- **项目空间模式入参**：
  - `action`: `"create" | "update" | "delete"`
  - `layer?`（`create` 必填，限定 `L0` / `L1` / `L2`）
  - `id?`（`update`/`delete` 必填）
  - `base_version?`（`update`/`delete` 必填）
  - `changes?`（`create`/`update` 必填，受控对象）：
    - **核心受管字段白名单**：`title`、`tags`、`lifecycle`、`validity`、`business_fact_as_of`、`profile_hint`、`parent_id`、`body`、局部正文替换 `replace: {before, after}`；
    - **空间扩展业务字段白名单**：允许 `config.toml` 中该空间 `allowed_extra_fields` 声明的业务字段（如 `work` 空间的 `project`、`owner`、`fact_status`、`evidence_status` 等）；
    - **永久禁写系统字段**：`id`、`space_id`、`layer`、`version`、`path`、`file_path`、`workspace` 及任意未在白名单内的字段一律拒绝。
  - `summary`: 简明变更说明（必填）
  - `evidence`: 本次用户明确指示或授权依据（必填）
- **画像整理模式（`profile_curation`）入参**（工程拍板）：
  - 仅允许针对固定 `id = "user_profile"` 执行 `create`（首次初始化 `user/profile.md`）或 `update`（带最新 `base_version`），禁止 `delete` 整文件，禁止写回任何项目空间卡；
  - `changes` 采用**条目级增量操作**（`add_items` / `update_items` / `remove_item_ids`），严禁整表覆盖：
    - 每条新增或更新的偏好必须提供本整理会话 `mem_read` 返回的至少一个有效 `source_token` + `source_version`（服务端校验该凭据确实属于当前 `--allowed-spaces` 内的有效卡片且当前仍含 `profile_hint`；不支持无来源卡支撑的纯口头条目，若要沉淀新偏好须先在项目卡写入 `profile_hint`）；
    - 当本次会话仅授权了部分空间时，服务端**强制保留** `user/profile.md` 中来源属于未授权空间的既有条目，禁止修改或删除。
- **服务强制执行链路（双闸门禁 + 守卫 + 原子事务）**：
  1. **只读与审批双闸门禁**（工程拍板）：
     - 闸门 A（配置开关）：检查 `全局 read_only == false` 且目标空间/画像 `read_only == false`，否则返回 `READ_ONLY`；
     - 闸门 B（审批可验证前提）：因 MCP `stdio` 的 `tools/call` 协议本身不携带宿主事后回传的审批令牌，服务端要求受信任宿主启动配置显式传入 `--host-approval-verified`（仅在宿主已安装并验证通过 `PreToolUse` `force_ask` 钩子时配置），缺失该受信任启动声明视为“断审批”，服务端一律拒写并返回 `APPROVAL_UNVERIFIED`；严禁接受模型工具参数中的 `approved: true`。
     - 宿主侧审批展示：`PreToolUse` 钩子将本次调用的“空间、动作、目标 ID、变更摘要、依据及 `replace`/字段变更预览”格式化进 `force_ask` 的 `reason` 中，同时 Agent 规则要求在发起 `mem_write` 前于对话内输出完整前后差异。**阶段 2 IDE Go/No-Go 红线**：若 IDE 实测发现 `PreToolUse` 无法拦截 `mem_write` 或弹窗无法展示清晰审批信息，则不开放真实库写入并如实报告阻塞，由用户决策。
  2. **跨进程写锁**：获取 `<MEMORY_HOME>/private/locks/<space_or_profile>.lock`（带超时），超时拒绝写入。
  3. **锁内重校验**：重新校验绑定关系、目标归属、当前磁盘 `version == base_version`（不匹配返回 `VERSION_CONFLICT`）、`replace.before` 在目标正文中是否唯一匹配（0 次或多次匹配均返回 `REPLACE_NOT_UNIQUE` 并停止）、字段白名单与治理枚举校验。
  4. **无变更短路**：计算出的新内容与磁盘原文完全一致时返回 `status: "unchanged"`，不产生冗余备份与写盘。
  5. **写前备份 + 原子落盘 + 守卫终审 + 失败回滚**：
     - 先备份原文件（含原路径元数据，用于跨 `L0_Active`/`L0_Closed` 移动时还原）至 `private/backups/<timestamp>_<id>.md`（路径不透出给 Agent）；
     - 写入目标目录临时文件并 `fsync`，再使用 `os.replace` 原子替换/移动（`delete` 则原子移入 `private/trash/`）；
     - 落盘后重读并执行**两级终审守卫**：① 强制内置核心守卫（UTF-8 解析、ID 唯一性、层级/目录一致、必填字段与枚举、无双日期混用）；② 若该空间在 `config.toml` 配置了可选 `guard_command`，以子进程隔离方式执行外部守卫并施加 `guard_timeout_seconds` 超时——**守卫缺失、非零退出或超时一律判失败（fail-closed）**；
     - 终审失败立即从备份原子恢复原状（含目录位置）；若恢复亦失败，写入 `private/locks/FROZEN` 冻结标记阻止后续所有写入并报错提示人工处理，绝不返回成功。

### 5.6 顶层用户画像（`user/profile.md`）结构与只读失效校验
`user/profile.md` 采用带结构化内部来源块（服务端维护，普通会话读取时剥离）的 UTF-8 Markdown：
- 每个已批准偏好条目记录：`item_id`、通用偏好文本、`confirmed: true`、以及服务端内部校验元数据 `sources: [{space_id, card_id, card_version}]`；
- **纯只读动态核验**（工程拍板）：`mem_read("user_profile")` 严禁产生任何写盘副作用（完全兼容 `read_only = true`）。每次读取时，服务端实时核验每条目 `sources` 的磁盘状态（来源存在、未删除、版本未变、仍有效且仍保留 `profile_hint`）：
  - 在**普通会话**中：失效条目自动暂停展示，仅返回核验通过的通用结论，隐藏所有其他空间名称、来源 ID、正文与路径；
  - 在**画像整理会话**中：向整理者显式标出 `status: "pending_review"` 的失效条目及失效原因（不含其他空间正文），供用户重审更新或移除。

---

## 6. BlazeBrain 升级与切换方案（受门禁保护）

`BlazeBrain` 升级严格排在阶段 4，**前置条件是阶段 0–3 全部沙箱验收通过且 IDE 联调已验证**：

1. **只读盘点（零改动）**：运行离线命令 `uv run memdock-migrate inspect --source "C:\Users\15680\Documents\BlazeBrain\02 Areas\Memory"`，输出 154 份文件清单、分类统计（确认 20 L0 + 132 L1 [23 current, 109 non-current] + 2 索引）、缺失 `business_fact_as_of` 清单与潜在 frontmatter 异常，供用户审阅。
2. **受控副本迁入（只读试运行）**：经用户确认目标 `<MEMORY_HOME>` 路径后，执行 `stage` 将 `L0_Active/`、`L0_Closed/`、`L1/` **复制**至 `<MEMORY_HOME>/spaces/work/`，仅在副本中补齐稳定 `id`，保留原文、全部既有字段与目录结构；`MEMORY_INDEX.md` 与 `L1_CATALOG.md` 仅作核对对照，不作为业务卡片入库。
3. **只读回归验收**：在 `BlazeBrain` 挂载 `.agents/plugins/memory-hub/`（此时 `config.toml` 仍为 `read_only = true`），实测检索活跃 L0、23 张 `current` L1 精确召回、109 张非 current 不混入默认结果、按章节读取长卡，确认无误。
4. **备份与显式切换**：用户确认对原 `BlazeBrain/02 Areas/Memory/` 做好备份后，由用户决定将 `config.toml` 改为 `read_only = false`；同步更新 `BlazeBrain/AGENTS.md`（记忆入口指向 MCP 三工具，明确 `02 Areas/Memory/` 冻结为只读历史备份、不做双向同步，`人脉关系` 与 `04 Archives归档` 维持原机制）并适配 `memory-dream` 技能（探针仍作只读变动雷达，记忆回写改为调用 MCP）。
5. **回退预案**：切换前原 `02 Areas/Memory/` 零改动；切换后任意时刻若需回退，只需禁用 `.agents/plugins/memory-hub/` 插件、恢复 `AGENTS.md` 中的原入口说明，即可无缝回到旧体系。

---

## 7. 实施阶段与验收标准（对齐 V1.3 第 7 节）

| 阶段 | 核心交付 | 必须通过的验证 |
| --- | --- | --- |
| **0. 工程与沙箱** | `MemDock` 项目骨架、配置解析、3 个隔离沙箱空间（`work`/`family`/`investing`） | 零触碰真实库；未绑定、多根歧义、路径越界、符号链接逃逸均拒绝 |
| **1. 定位与读回** | `stdio` MCP 服务、`mem_index`、`mem_read`、Agent 规则模板、性能基准脚本 | 三空间同名“计划”卡越界返回为 **0**；两字中文可召回；长文大纲/章节读回正常；IDE 真实调用验证并记录 Roots 探测结果 |
| **2. 可控写入** | `mem_write`（`create`/`update`/`delete`）、锁、乐观版本、写前备份、原子落盘、回滚、回收站、`PreToolUse` Hook | 沙箱新建/跨会话读回/更新/删除全通过；双窗口并发旧版本报 `VERSION_CONFLICT`；断审批/守卫失败/写盘失败原文零损坏；IDE 实测逐次确认弹窗 |
| **3. 顶层用户画像** | `profile_hint`、`profile_curation` 会话模式、共享只读视图、来源失效校验 | 未授权片段不入候选；两空间提炼偏好在第三空间可读且不可反查来源；拒绝保存不改旧画像；来源修改/删除/撤回后偏好立即暂停返回 |
| **4. BlazeBrain 接入** | 离线盘点与受控副本迁入、工作区插件配置、`AGENTS.md`/`memory-dream` 适配清单 | 154 份核对一致（23 current L1 准确隔离）；用户确认备份后开放写入；重启数据不丢失；关闭 IDE 无常驻进程 |

每阶段验收须按 V1.3 要求逐项出具四类状态报告：**沙箱通过 / IDE 已验证 / 未验证及原因 / 待用户授权**。

---

## 8. 留给实施规划与开发者的决定

以下工程细节无需再向用户确认，由后续实施计划与开发阶段自行择优决定并保持测试覆盖：
1. `src/memdock/` 内部子模块拆分方式与类命名；
2. Frontmatter 保留式解析/回写库选型（如纯标准库定向行级更新 vs `ruamel.yaml` / `PyYAML`，要求通过既有 BlazeBrain 卡片样本的往返无损测试）；
3. Windows 跨进程文件锁的具体实现方式（如 `msvcrt.locking` 或原子锁文件 + 过期锁保护）；
4. 离线迁移/核对 CLI 的具体子命令与参数命名；
5. 长文触发默认 `outline` 与 `full` 预算的具体字符阈值（建议 4,000 / 12,000 字符，测试可配置）。
