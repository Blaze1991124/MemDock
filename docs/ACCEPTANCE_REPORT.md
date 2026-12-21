# MemDock 验收报告（V1.5 — ToC 轻量化泛化与开源发布就绪）

- **日期**：2026-12-21
- **版本**：`0.2.0`（V1.5，基于 V1.3 基线 `c4c7d7e` 增量演进）
- **环境**：Windows (`win32`)、Python `3.12.15`、`uv`、`pytest-9.2.0`、`pluggy-1.7.0`、`anyio-4.16.0`
- **范围声明**：已完成 V1.5 规范全部 5 个核心任务——双存储模式内核（`external` / `in_repo`）、私密判断防外泄护栏（`visibility`）与内置 Space Presets / 自包含打包脚本、多客户端 Host Adapters（一等支持 `antigravity` & `codex`，同步兼容 `claude-desktop` / `claude-code` / `cursor` / `generic`）与 `.git/info/exclude` 零污染接入、统一 `memdock` CLI 与 Markdown/Obsidian 泛化导入器，以及开源发布卫生（中英双语 `README.md`、`Apache-2.0` `LICENSE`、三端 GitHub Actions CI、全量公开文件脱敏与文档同步）。全量自动化测试 **116/116 PASSED**（0 失败、0 警告），100% 向后兼容 V1.3 `config.toml`、全部 89 项既有测试及旧 `memdock-*` 入口；未触碰本机任何生产记忆库。

---

## 1. 验收总览（V1.5 验收口径）

| 验收维度 | 沙箱自动化验证 | 说明与关键边界 |
| --- | --- | --- |
| **Task 1：双存储模式内核（`external` / `in_repo`）** | **通过**：`tests/test_storage_modes.py`（9 passed） | 验证 `resolve_memory_home` 优先级、V1.3 `config.toml` 零修改兼容、`in_repo` 卡片写回 `<workspace>/.memdock/` 且 `private/{locks,backups,trash}` 与 `user/profile.md` 严格外置、`dot-root` 放行卡片同时拦截 `.git/` 与 `private/`、防逃逸/防符号链接越界/防空间重叠、`in_repo` + `profile_curation` 与 `admin` 跨模式恢复、同空间不同 `client` 共享。 |
| **Task 2：`visibility` 防外泄、Space Presets 与打包脚本** | **通过**：`tests/test_visibility_and_presets.py`（5 passed） | 验证 `visibility` 缺省 `"private"`、非法值拒绝 `INVALID_ARGUMENT`、`mem_read` 返回 `visibility` 与防外泄边界声明、`mem_index` 保持严格 8 键契约、`profile_curation` 兼容 `private` 卡片；验证 4 个内置预设（`general` / `work-projects` / `personal-life` / `investing`）及 `importlib.resources` 读取 `src/memdock/bundled/` 脚本。 |
| **Task 3：多客户端 Host Adapters 与 `.git/info/exclude`** | **通过**：`tests/test_adapters.py`（6 passed）+ `tests/test_bind.py`（5 passed） | 验证标准 `.git/` 与 Git worktree `.git` 指针文件幂等写入 `info/exclude`（绝不修改 `.gitignore`）；验证 `codex` 合并 `.codex/config.toml` 保留既有服务、`antigravity` 自包含复制 `mem_write_gate.py`、`claude-code` / `cursor` 合并 JSON、`claude-desktop` / `generic` 零落盘且 `verify_bindings` 返回 `aligned: True`；验证 `in_repo` 绝不忽略 `memory_subdir`。 |
| **Task 4：统一 `memdock` CLI 与 Markdown/Obsidian 导入** | **通过**：`tests/test_cli_and_import.py`（5 passed）+ `tests/test_migrate_and_benchmark.py`（7 passed） | 验证 `memdock init` 默认 `generic` / `external` / `read_only=false` / `ask_delete_only` 且 `doctor` 健康、`in-repo` + `codex` 闭环；验证 `memdock import --from obsidian` 导入到已初始化空间时加锁、跳过 `.obsidian/` 与 `.git/`、同名去重、不覆盖既有卡片、无损备份冲突 frontmatter 至 `imported_*` 字段、`--dry-run` 零落盘、子命令委派至 `admin` / `legacy` 迁移。 |
| **Task 5：开源发布卫生、三端 CI 与文档** | **通过**：`tests/test_repo_hygiene.py`（2 passed） | 验证 `README.md`（中英双语）、`LICENSE`（Apache 2.0）、`.github/workflows/ci.yml`（`ubuntu-latest` / `macos-latest` / `windows-latest` × Python 3.11 / 3.12）存在且为无 BOM UTF-8；全量扫描 `src/`、`templates/`、`tests/`、`README.md`、`.github/` 零个人路径与私人项目名残留。 |
| **V1.3 基线回归（核心隔离、索引、MCP stdio、画像、运维）** | **通过**：既有 89 项测试全部 `PASSED` | 零破坏性变更；性能基线沿用 V1.3 实测 154 卡合成基准（`cold_start_ms = 177.756 ms`，`query_p50_ms = 4.95 ms`，`query_p95_ms = 5.544 ms`，`consistent_results = true`）。 |

---

## 2. 实测测试明细

### 2.1 全量自动化测试：`uv run --no-sync pytest -v`

- **退出码**：`0`
- **结果**：`116 passed in 21.34s`（0 failed，0 warnings）
- **覆盖文件（15 组）**：
  - `tests/test_adapters.py`（6 passed）
  - `tests/test_admin.py`（5 passed）
  - `tests/test_bind.py`（5 passed）
  - `tests/test_cli_and_import.py`（5 passed）
  - `tests/test_config_and_security.py`（19 passed）
  - `tests/test_frontmatter_and_cards.py`（9 passed）
  - `tests/test_guards_and_writer.py`（10 passed）
  - `tests/test_hooks_and_templates.py`（5 passed）
  - `tests/test_index.py`（10 passed）
  - `tests/test_mcp_server.py`（10 passed）
  - `tests/test_migrate_and_benchmark.py`（7 passed）
  - `tests/test_profile.py`（9 passed）
  - `tests/test_repo_hygiene.py`（2 passed）
  - `tests/test_storage_modes.py`（9 passed）
  - `tests/test_visibility_and_presets.py`（5 passed）
- 合计：`6 + 5 + 5 + 5 + 19 + 9 + 10 + 5 + 10 + 10 + 7 + 9 + 2 + 9 + 5 = 116` passed。

### 2.2 合成沙箱性能基准（沿用 V1.3 实测基线）

- **命令**：`uv run --no-sync python -m memdock.benchmark --card-count 154 --repeats 40 --json`
- **结果**：`cold_start_ms = 177.756 ms`（< 1000 ms）、`query_p50_ms = 4.95 ms`、`query_p95_ms = 5.544 ms`（远低于 100 ms 复评线，相比纯扫盘 `195.51 ms` 提速约 35×）、`consistent_results = true`。

---

## 3. 尚未在外部宿主真机实测项（说明）

1. **GitHub Actions 远端三端 Runner 实跑**：`.github/workflows/ci.yml` 已在本地通过结构与矩阵校验，首次推送到 GitHub 远端后将触发 `ubuntu-latest` / `macos-latest` / `windows-latest` × Python 3.11 / 3.12 远端实跑。
2. **ChatGPT Codex CLI / Claude Code / Cursor 真机端到端交互**：适配器生成的配置文件结构、合并保真与 `verify_bindings` 对齐均已通过自动化测试验证，真实客户端 UI 弹窗与会话交互待在对应宿主中实测复核。
3. **刷新本地 `.venv/Scripts/memdock.exe` 垫片**：在关闭占用旧 `memdock-server.exe` 的宿主进程后，执行一次 `uv sync --dev` 即可在 `.venv/Scripts/` 注册统一的 `memdock` 可执行垫片。
