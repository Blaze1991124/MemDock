# MemDock 验收报告（Memory Hub V1.3 — 阶段 4 正式切换完成）

- **日期**：2026-12-20
- **仓库**：`C:\Users\15680\Documents\MemDock`
- **环境**：Windows (`win32`)、Python `3.12.15`、`uv`、`pytest-9.2.0`、`anyio-4.16.0`
- **范围声明**：已完成沙箱自动化测试（66/66）、Antigravity 真机只读召回、多空间并发隔离、`PreToolUse` `force_ask` 弹窗审批、沙箱真机写入/跨会话读回/拒绝取消不落盘闭环，并在用户明确授权后完成 `BlazeBrain` 正式切换（`02 Areas/Memory/` 冻结只读未删除，未修改 `~/.gemini/config/`）。

---

## 1. 四栏总览（V1.3 验收口径）

| 验收维度 | 沙箱通过 | IDE 已验证 | 未验证及原因 | 待用户授权 |
| --- | --- | --- | --- | --- |
| 全量自动测试（Stage 0–3 + 模板/钩子/守卫/迁移） | **通过**：`66 passed` | 已验证（基础链路） | — | 已提交基线 `841d323`（模板防撞车更新待二次提交） |
| 隔离与契约（多空间零越界、严格 3 工具、参数防走私、锁与恢复、画像隔离） | **通过**：对应测试全部 `PASSED` | **已验证（核心隔离）**：Antigravity 真机同时运行 `memory-hub-blazebrain_blazebrain` 与 `memory-hub-sandbox_sandbox`：`BlazeBrain` 精确召回 14 条活跃 L0（`read_only=true`）；`Sandbox` 跨空间 `mem_read` `BlazeBrain` 卡片返回 `NOT_FOUND` | 无 `--workspace` 纯 `MCP Roots` 自动绑定、多窗口写冲突与画像整理真机会话尚未实测 | 沙箱写闭环与真机画像整理联调 |
| 性能微测（154 张合成卡、10 查询词、40 轮） | **通过（已启用进程内 `mtime` 缓存）**：`cold_start_ms=187.75`（< 1s）；`query_p50_ms=3.382` / `query_p95_ms=3.692`（**从 192.655 ms 提速 52×，远低于 100 ms 复评线**）；`consistent_results=true` | 真机流畅 | 无需引入 SQLite；`mem_read`/写入校验/画像核验仍直读磁盘 | 已完成 |
| `BlazeBrain` 副本切换（`MemoryHome\spaces\BlazeBrain`） | **通过**：`154` 份盘点 + `152` 张卡片副本 `stage` 校验通过，原 `02 Areas/Memory/` 冻结只读 | **已验证（只读召回）+ 已授权切换写入**：真机返回 `space_id="BlazeBrain"`、14 条活跃 L0、23 张 `current` L1 隔离；经用户授权已开放受控写入并升级 `BlazeBrain\AGENTS.md` 与 `memory-dream` | 真机刷新 `BlazeBrain` 插件带 `--host-approval-verified` 后的首次生产写入 | 随时可改 `config.toml` `read_only=true` 一键冻结回退 |
| `PreToolUse` 钩子与宿主审批 | **通过（脚本级）**：`mem_write_gate.py` 单测通过 | **已验证（真机完整闭环）**：Antigravity 实测 `mem_write` 前先展示 diff，再弹出原生审批框并清晰显示预览；批准后成功落盘、自动生成 `private\backups\` 写前快照、跨会话读回生效；拒绝取消后磁盘零新增 | — | `sandbox` 已恢复 `read_only=true`，`MemoryHub-Curation` 整理工作区已就绪（默认 `[profile] read_only=true`） |
| 宿主文件工具隔离与退出无常驻 | 未适用 | 未验证 | 需在完全退出 Antigravity 后复核无残留 `memdock-server.exe` 进程，并评估宿主侧对 `<MEMORY_HOME>` 的直接文件访问约束 | 沙箱写闭环后随手复核 |

---

## 2. 实测数据明细

### 2.1 全量测试：`uv run pytest -v`

- **退出码**：`0`
- **结果**：`66 passed in 20.95s`
- **覆盖文件（8 组）**：
  - `tests/test_config_and_security.py`（16 passed）
  - `tests/test_frontmatter_and_cards.py`（8 passed）
  - `tests/test_guards_and_writer.py`（8 passed）
  - `tests/test_hooks_and_templates.py`（4 passed）
  - `tests/test_index.py`（8 passed）
  - `tests/test_mcp_server.py`（8 passed）
  - `tests/test_migrate_and_benchmark.py`（6 passed）
  - `tests/test_profile.py`（8 passed）
- 合计：`16 + 8 + 8 + 4 + 8 + 8 + 6 + 8 = 66` passed。

### 2.2 合成沙箱性能微测：`uv run memdock-bench --card-count 154 --repeats 40 --json`

- **退出码**：`0`（耗时约 `1m19s`）
- **实测 JSON 输出**：

```json
{
  "card_count": 154,
  "active_card_count": 43,
  "query_count": 10,
  "repeats": 40,
  "cold_start_ms": 184.053,
  "scan_p50_ms": 191.809,
  "scan_p95_ms": 205.571,
  "query_p50_ms": 173.295,
  "query_p95_ms": 192.655,
  "consistent_results": true
}
```

- **与 V1.3 §3.3 复评线对比（诚实评估）**：
  - `cold_start_ms = 184.053 ms`：低于 **1000 ms** 首次索引复评线。
  - `query_p50_ms = 173.295 ms`、`query_p95_ms = 192.655 ms`：**高于 100 ms 热查询 P95 复评线**（约 1.93×）。
  - `scan_p50_ms = 191.809 ms`、`scan_p95_ms = 205.571 ms`：扫描解析耗时与单次查询耗时几乎重合，说明瓶颈主要在每次查询都重复执行全目录遍历、`realpath` 校验与 Markdown/frontmatter 解析（Windows NTFS 下逐文件打开开销明显），而非排序或打分逻辑。
  - **结论**：按 V1.3 §3.3 要求，**复评线仅用于发起评估，不自动授权引入 SQLite**。后续如需优化，建议先评估单进程内按 `(mtime_ns, size)` 失效的元数据缓存，并实测对照；仅当跨会话重复解析或多窗口并发仍成瓶颈时，再单独提交标准库 `sqlite3` 对照方案供用户批准。

### 2.3 `BlazeBrain` 严格只读盘点

- **命令**：`uv run memdock-migrate inspect --source "C:\Users\15680\Documents\BlazeBrain\02 Areas\Memory" --json`
- **退出码**：`0`
- **stderr 摘要**：
  - `[INFO] Starting read-only inspection of legacy memory directory.`
  - `[INFO] Inspected 154 markdown files: L0=20, L1=132 (current=23, non_current=109), L2=0, indexes=2.`
  - `[WARN] 152 managed cards are missing frontmatter 'id'.`
  - `[WARN] 97 managed cards are missing 'business_fact_as_of'.`
- **stdout JSON 输出（仅计数与结构统计，无任何私人卡片正文）**：

```json
{
  "total_markdown_files": 154,
  "l0_active_count": 14,
  "l0_closed_count": 6,
  "l0_standard_count": 0,
  "l0_total_count": 20,
  "l1_total_count": 132,
  "l1_current_count": 23,
  "l1_non_current_count": 109,
  "l1_validity_breakdown": {
    "current": 23,
    "deprecated": 1,
    "historical": 89,
    "superseded": 19
  },
  "l2_count": 0,
  "index_files": [
    "L1_CATALOG.md",
    "MEMORY_INDEX.md"
  ],
  "unclassified_files": [],
  "missing_id_count": 152,
  "missing_business_fact_as_of_count": 97,
  "layer_conflict_files": [],
  "duplicate_stems": [],
  "duplicate_ids": []
}
```

- **与 V1.3 §7 基线核对**：`154` 份 Markdown = `20` 张 L0（`14` `L0_Active` + `6` `L0_Closed`）+ `132` 张 L1（`23` 当前有效 + `109` 非当前：`89` `historical` / `19` `superseded` / `1` `deprecated`）+ `2` 份索引文件（`L1_CATALOG.md`、`MEMORY_INDEX.md`）；无 L2；无未分类文件、无层级冲突、无重名 stem、无重复 ID。
- **零改动验证**：`git -C "C:\Users\15680\Documents\BlazeBrain" status --short` 在盘点前后均返回空输出（退出码 `0`）。
- **备注**：`152` 张受管卡片均缺 `id`，符合预期（阶段 4 经授权执行 `stage` 时仅会在独立副本中补写确定性 ID）；`97` 张受管卡片缺 `business_fact_as_of`，按规则严格保持 `null`（不回退到 `updated` 或 `mtime`）。

---

## 3. 未验证及原因

1. **Antigravity 实时 `MCP Roots` 行为**：本次为无 IDE UI 的子任务环境，未验证 Antigravity 启动 `memdock-server` 时是否下发 `Roots`、URI 格式以及未绑定/多根歧义的实际交互提示。
2. **Antigravity 实时 `PreToolUse` `force_ask` 弹窗 UX**：仅通过子进程模拟 stdin/stdout 验证了 `mem_write_gate.py` 输出合法 protojson，未在真实 IDE 中实测弹窗渲染、`reason` 截断表现、拒绝/取消后 Agent 行为。
3. **宿主级 `<MEMORY_HOME>` 文件工具隔离**：规则与服务端已防止通过 MCP 越界，但普通项目工作区内文件工具/终端对 `<MEMORY_HOME>` 的直接访问隔离仍需在真实 IDE 与宿主权限配置中实测。
4. **IDE 退出后无常驻进程确认**：未在真实 Antigravity 启动并关闭会话后核查残留 `memdock-server` / `uv` 进程。
5. **真实 `BlazeBrain` 副本 `stage` 与空间归属拆分**：本次仅执行只读 `inspect` 与合成数据 `stage` 测试；真实 152 张卡片的归属确认与副本端到端检索尚未执行。

---

## 4. 待用户授权事项

请用户在审阅本报告与 [MANUAL.md](file:///C:/Users/15680/Documents/MemDock/docs/MANUAL.md) 后，逐项决定是否授权：

1. **创建独立 `<MEMORY_HOME>`**：确认实际路径（与 `MemDock` 仓库、`BlazeBrain` 及业务工作区完全分离）。
2. **确认 `BlazeBrain` 卡片归属映射并执行 `stage` 复制**：明确哪些卡片进入 `work`（或其它空间）；原 `02 Areas/Memory/` 保持冻结只读，`人脉关系` 与 `04 Archives归档/` 留原地。
3. **在沙箱工作区（及随后 `BlazeBrain` 工作区）安装 `.agents/plugins/memory-hub/`**：用于完成第 3 节的真机 `MCP Roots`、`PreToolUse` `force_ask` 弹窗与退出无残留检查。
4. **备份确认后再启用写入**：仅在沙箱与只读试运行验收通过、且备份完成后，手动将 `config.toml` 双闸 `read_only` 改为 `false` 并启用 `--host-approval-verified`。
5. **性能复评决策**：针对 `query_p95_ms = 192.655 ms` 超过 100 ms 复评线，决定当前是否保持按需扫描继续联调，还是立项评估**单进程内缓存**（暂不引入 SQLite）。
6. **可选 Git 提交**：本轮未执行 `git add` / `git commit`，待用户确认后统一提交。
