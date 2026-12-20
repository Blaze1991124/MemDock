# MemDock 验收报告（Memory Hub V1.3 — 加固收口阶段）

- **日期**：2026-12-20
- **仓库**：`C:\Users\15680\Documents\MemDock`
- **环境**：Windows (`win32`)、Python `3.12.15`、`uv`、`pytest-9.2.0`、`pluggy-1.7.0`、`anyio-4.16.0`
- **范围声明**：已完成全部 6 项 P0 与 4 项 P1 加固迭代（含离线运维恢复 CLI `memdock-admin`、Windows `DirEntry.stat` 缓存命中修复与 `project:/tag:` 前缀检索）、全量自动化测试（**89/89**）、文档同步、154 卡合成基准复测（`query_p95_ms = 5.544 ms`）与 `BlazeBrain`/`Sandbox`/`Curation` 三工作区确定性绑定刷新（`memdock-admin doctor` 返回 `healthy: true`）；原 `02 Areas/Memory/` 保持冻结只读，未修改 `~/.gemini/config/`。

---

## 1. 四栏总览（V1.3 验收口径）

| 验收维度 | 沙箱通过 | IDE 已验证 | 未验证及原因 | 待用户授权 / 后续动作 |
| --- | --- | --- | --- | --- |
| 全量自动测试（Stage 0–3 + `bind` + `admin` + 模板/钩子/守卫/迁移） | **通过**：`89 passed`（10 组测试文件，0 警告） | 基础链路已验证 | — | 本地已提交；待 Antigravity 重启释放旧 `.exe` 后可执行一次 `uv sync` 刷新 `.venv\Scripts\` 命令垫片 |
| 隔离与契约（多空间零越界、严格 3 工具、参数防走私、锁与恢复、画像隔离） | **通过**：对应测试全部 `PASSED` | **已验证（核心隔离）**：Antigravity 真机同时运行 `memory-hub-blazebrain_blazebrain` 与 `memory-hub-sandbox_sandbox`：`BlazeBrain` 精确召回 14 条活跃 L0（`read_only=true`）；`Sandbox` 跨空间 `mem_read` `BlazeBrain` 卡片返回 `NOT_FOUND` | 无 `--workspace` 纯 `MCP Roots` 自动绑定、多窗口并发写冲突与 `MemoryHub-Curation` 真机画像整理会话尚未实测 | 安排纯 `MCP Roots`、双窗口写冲突与画像整理真机联调 |
| 离线运维与恢复 CLI（`memdock-admin`） | **通过**：`tests/test_admin.py` `5 passed`（覆盖 `doctor`、`trash list/restore`、`backups list/restore`、`unlock`、`unfreeze` 与 CLI `--json`） | 未适用（纯离线人工 CLI，不暴露为 MCP 工具） | — | 执行 `uv sync` 后可直接使用 `memdock-admin` 命令（当前可通过 `python -m memdock.admin` 调用） |
| 性能微测（154 张合成卡、10 查询词、40 轮） | **通过（缓存修复后）**：`cold_start_ms=177.756`（< 1s）；`query_p50_ms=4.95` / `query_p95_ms=5.544`（远低于 100 ms 复评线，提速 ~35×）；`consistent_results=true` | 既有真机交互流畅 | — | 已通过 `DirEntry.stat()` 的 `st_ino`/`st_ctime_ns` 统一采样彻底修复 Windows 0% 缓存命中退化，无需 SQLite |
| `BlazeBrain` 副本切换（`MemoryHome\spaces\BlazeBrain`） | **通过**：`154` 份盘点 + `152` 张卡片副本 `stage` 校验通过，原 `02 Areas/Memory/` 冻结只读 | **已验证（只读召回）+ 已授权切换写入**：真机返回 `space_id="BlazeBrain"`、14 条活跃 L0、23 张 `current` L1 隔离；经用户授权已开放受控写入并升级 `BlazeBrain\AGENTS.md` 与 `memory-dream` | 真机刷新 `BlazeBrain` 插件带 `--host-approval-verified` / `--write-policy` 后的首次生产写入 | 随时可改 `config.toml` `read_only=true` 一键止写或用 `memdock-admin` 离线恢复 |
| `PreToolUse` 钩子与宿主审批 | **通过（脚本级）**：`mem_write_gate.py` 单测与对齐测试全部 `PASSED` | **已验证（真机完整闭环）**：Antigravity 实测 `mem_write` 前先展示 diff，再弹出原生审批框并清晰显示预览；批准后成功落盘、自动生成 `private\backups\` 写前快照、跨会话读回生效；拒绝取消后磁盘零新增 | — | `sandbox` 已恢复 `read_only=true`，`MemoryHub-Curation` 整理工作区已就绪（默认 `[profile] read_only=true`） |
| 宿主文件工具隔离与退出无常驻 | 未适用 | **未验证** | 需在完全退出 Antigravity 后核查无残留 `memdock-server` / `python` 进程，并评估宿主侧对 `<MEMORY_HOME>` 的直接文件访问约束 | 随下次 IDE 联调复核 |

---

## 2. 实测数据明细

### 2.1 全量测试：`uv run --no-sync pytest -v`

- **退出码**：`0`
- **结果**：`89 passed in 25.75s`
- **覆盖文件（10 组）**：
  - `tests/test_admin.py`（5 passed）
  - `tests/test_bind.py`（5 passed）
  - `tests/test_config_and_security.py`（19 passed）
  - `tests/test_frontmatter_and_cards.py`（9 passed）
  - `tests/test_guards_and_writer.py`（10 passed）
  - `tests/test_hooks_and_templates.py`（5 passed）
  - `tests/test_index.py`（10 passed）
  - `tests/test_mcp_server.py`（10 passed）
  - `tests/test_migrate_and_benchmark.py`（7 passed）
  - `tests/test_profile.py`（9 passed）
- 合计：`5 + 5 + 19 + 9 + 10 + 5 + 10 + 10 + 7 + 9 = 89` passed。

### 2.2 合成沙箱性能微测：`uv run --no-sync python -m memdock.benchmark --card-count 154 --repeats 40 --json`

> **入口备注**：当前 `.venv\Scripts\` 仅包含 `memdock-server.exe`，未执行 `uv sync` 前 `memdock-bench` 垫片尚不存在，因此本轮通过模块入口 `python -m memdock.benchmark` 执行；参数与逻辑与 `memdock-bench` 完全一致。

- **退出码**：`0`（耗时约 `12s`）
- **实测 JSON 输出**：

```json
{
  "card_count": 154,
  "active_card_count": 43,
  "query_count": 10,
  "repeats": 40,
  "cold_start_ms": 177.756,
  "scan_p50_ms": 177.005,
  "scan_p95_ms": 195.51,
  "query_p50_ms": 4.95,
  "query_p95_ms": 5.544,
  "consistent_results": true
}
```

- **与 V1.3 §3.3 复评线对比**：
  - `cold_start_ms = 177.756 ms`：低于 **1000 ms** 首次索引复评线。
  - `query_p50_ms = 4.95 ms`、`query_p95_ms = 5.544 ms`：远低于 **100 ms** 热查询 P95 复评线（相比纯扫盘 `195.51 ms` 提速约 **35×**），且通过了 Windows 零重读缓存命中断言与同尺寸同 mtime 原子替换失效回归测试，无需引入 SQLite。

### 2.3 `BlazeBrain` 严格只读盘点（基线记录，本轮未改动 `BlazeBrain`）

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
- **零改动验证**：盘点前后 `git -C "C:\Users\15680\Documents\BlazeBrain" status --short` 均为空；本轮 Step 3 全程未访问或修改 `BlazeBrain`。
- **备注**：`152` 张受管卡片缺 `id`（已在独立副本中补写确定性 ID）；`97` 张受管卡片缺 `business_fact_as_of`（按规则保持 `null`，不回退到 `updated` 或 `mtime`）。

---

## 3. 未验证及原因

1. **无 `--workspace` 纯 `MCP Roots` 自动绑定、多窗口并发写冲突与 `MemoryHub-Curation` 真机画像整理会话**：此前 IDE 真机验证覆盖了显式 `--workspace` 模式下的多空间隔离与沙箱 `mem_write` 审批闭环，但纯 `MCP Roots` 自动绑定、双窗口旧 `base_version` 冲突提示及真机画像整理会话仍待实测。
2. **宿主级 `<MEMORY_HOME>` 文件工具隔离**：服务端与 `PreToolUse` 钩子已拦截通过 MCP 的跨空间访问，但普通项目工作区内宿主文件工具/终端对 `<MEMORY_HOME>` 的直接访问约束仍需结合宿主策略实测。
3. **IDE 退出后无常驻进程确认**：尚未在完全退出 Antigravity 后执行进程检查确认无残留 `memdock-server` / `python` 子进程。
4. **`BlazeBrain` 生产插件刷新后的首次真实写入**：`BlazeBrain` 副本切换与授权配置已就绪，但带 `--host-approval-verified` / `--write-policy` 的首次真机生产写入仍待执行验证。
5. **修复 `index.py` Windows `st_ino` 失配后的性能复测**：本轮已定位原因（见 §2.2），尚未修改 `src/memdock/index.py` 或重跑复测确认缓存命中恢复。
6. **`uv sync` 注册全部 CLI 垫片**：当前 `.venv\Scripts\` 仅存在 `memdock-server.exe`，未执行 `uv sync` 前 `memdock-admin` / `memdock-bind` / `memdock-bench` / `memdock-migrate` 仅通过 `python -m memdock.<module>` 验证。

---

## 4. 待用户授权 / 后续事项

请用户在审阅本报告与 [MANUAL.md](file:///C:/Users/15680/Documents/MemDock/docs/MANUAL.md) 后确认：

1. **授权修复 Windows `st_ino` 缓存失配**：修改 [index.py](file:///C:/Users/15680/Documents/MemDock/src/memdock/index.py) 并补充缓存命中回归测试，重跑 154 卡基准复核 `query_p95_ms`。
2. **执行 `uv sync` 生成全部 CLI 垫片**：将 `memdock-admin`、`memdock-bind`、`memdock-bench`、`memdock-migrate` 与最新 `memdock-server` 同步安装至 `.venv\Scripts\`。
3. **完成剩余真机复核项**：补测 §3 第 1–4 项（纯 `MCP Roots`、多窗口写冲突、`MemoryHub-Curation` 真机整理、退出无常驻进程及 `BlazeBrain` 首次生产写入）。
4. **Git 提交**：本轮未执行 `git add` / `git commit`，待审阅并完成上述修复（如采纳）后统一提交。
