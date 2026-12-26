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

---

## 4. V1.6 增量验收记录（`0.3.0` — 密钥护栏、工具标注、行号溯源、隐私块、Agent 引导与零配置安装）

- **日期**：2026-12-22
- **版本**：`0.3.0`（运行期依赖仍仅 `mcp>=2.4.0,<3`，零新增第三方依赖）
- **全量回归**：`uv run --no-sync pytest -v` → **133 passed in 19.56s**（0 failed，0 warnings；116 项既有测试 100% 原样通过 + 新增 17 项 V1.6 测试）

| 编号 | 迭代项 | 验证用例 | 核心验收结论 |
| --- | --- | --- | --- |
| **F1** | 纯标准库密钥扫描护栏（`secret_scan.py` + `SECRET_DETECTED`） | `tests/test_secret_scan.py`（5 passed）+ `tests/test_v16_features.py` | 覆盖 AWS / GitHub / GitLab / Anthropic / OpenAI / Google / Slack / Stripe Live / PEM / Bearer & Basic / DB URI 11 类高置信度规则与占位符防误报；写入前 Fail-Closed 拒绝且零原文回显，`in_repo` 零落盘，`delete` 放行，画像写入同步拦截；`markdown`/`obsidian`/`legacy` 导入默认跳过并输出 `[WARN]`，`--allow-secrets` 逃生阀可用。 |
| **F2** | MCP 标准 `ToolAnnotations` | `tests/test_v16_features.py` | `mem_index` / `mem_read` 标注只读幂等，`mem_write` 标注非只读且破坏性；序列化为标准 camelCase。 |
| **F3** | `mem_read` 正文相对章节行号与 1-hop 关联 | `tests/test_v16_features.py` | `SectionInfo` / `SectionContent` 追加 `start_line` / `end_line`（1-based 正文相对，空正文 `0/0`），`mem_read` 在 `outline` / `section` / `full` 模式返回行号与 `line_count`，复用既有 `same_space_refs`。 |
| **F4** | 段落级 `<private>...</private>` 隐私块与 snippet 脱敏 | `tests/test_v16_features.py` | 支持嵌套、未闭合 Fail-Closed、围栏代码块忽略；`mem_read` 返回顶层与分章节 `has_private_blocks` 与 `private_line_ranges`；`DATA_BOUNDARY_NOTICE` 明确全 `visibility` 禁传；`mem_index` snippet 脱敏 `<private>` 与存量凭据，严格维持 8 键契约。 |
| **F5** | Agent 引导与写入格式自描述 | `tests/test_v16_features.py` | MCP 握手下发路径无关 `instructions`；`mem_write.changes` 声明核心字段与枚举；非法字段与状态值报错直接列出合法名单；规则文件新增“写卡规范”并同步模板。 |
| **F6** | Agent 友好的零配置安装部署 | `tests/test_v16_features.py` | `memdock init` 自动推导 Git 根目录、`space_id` 与多客户端标记，无信号返回退出码 `3`（`needs_client`），支持 `--dry-run`、重复执行幂等 `already_bound`、`--link-rules`、临时 `uvx` 缓存环境拦截与相对路径 JSON 输出；新增 `docs/INSTALL_FOR_AGENTS.md` 与 `README.md` 快速引导。 |
| **H1/H2** | 依赖下限与版本统一 & 仓库卫生 | `tests/test_v16_features.py` + `tests/test_repo_hygiene.py`（2 passed） | `pyproject.toml` 声明 `mcp>=2.4.0,<3`、`version = "0.3.0"`，`_SERVER_VERSION` 与 `__version__` 统一读取包元数据；全部新增代码、测试与文档通过 `test_repo_hygiene.py`。 |

---

## 5. `0.3.1` 开源增长与发布就绪验收记录

- **日期**：2026-12-23
- **版本**：`0.3.1`（运行期依赖保持仅 `mcp>=2.4.0,<3`；零新增第三方依赖）
- **环境刷新**：`uv sync --dev` → `memdock==0.3.0` 升级至 `memdock==0.3.1`（退出码 `0`）
- **CLI 版本校验**：`uv run --no-sync memdock --version` → `memdock 0.3.1`（退出码 `0`）
- **全量回归**：`uv run --no-sync pytest -v`（`PYTHONUTF8=1`）→ **141 passed in 28.91s**（0 failed，0 warnings）
- **构建产物**：`uv build` → 成功生成 `dist\memdock-0.3.1.tar.gz` 与 `dist\memdock-0.3.1-py3-none-any.whl`（退出码 `0`，零元数据警告）

| 迭代项 | 验证内容 | 结论 |
| --- | --- | --- |
| **规则默认英文化（`--lang`）** | `memdock init` / `bind` / `curate` 默认 `--lang en`（输出无 CJK 字符），`--lang zh` 保留完整中文规则；英文主模板与 `doctor`/`verify` 对齐 | **通过**：`tests/test_adapters.py`、`tests/test_hooks_and_templates.py`、`tests/test_cli_and_import.py`、`tests/test_v16_features.py` |
| **README 中英拆分** | 英文首页 `README.md`（仅顶部切换链接含 `简体中文`）+ 中文镜像 `README.zh-CN.md` | **通过**：`tests/test_repo_hygiene.py` |
| **PyPI 元数据与发布流** | PEP 639 `license = "Apache-2.0"`、`license-files`、`keywords`、`classifiers`、`[project.urls]`、`.github/workflows/release.yml`、`templates/config.example.toml` | **通过**：`uv build`、`tests/test_hooks_and_templates.py` |
| **社区基建与版本同步** | `SECURITY.md`、`CONTRIBUTING.md`、`CHANGELOG.md`、Issue/PR 模板、`docs/MANUAL.md`、`AGENTS.md` | **通过**：`tests/test_repo_hygiene.py`、`tests/test_bundled_sync.py` |

---

## 6. `0.3.2` 开源展示、CI 与社区规范验收记录

- **日期**：2026-12-23
- **版本**：`0.3.2`（运行期依赖保持仅 `mcp>=2.4.0,<3`；零新增第三方依赖）
- **环境刷新**：`uv sync --dev` → `memdock==0.3.1` 升级至 `memdock==0.3.2`（退出码 `0`）
- **CLI 版本校验**：`uv run --no-sync memdock --version` → `memdock 0.3.2`（退出码 `0`）
- **全量回归**：`uv run --no-sync pytest -v` → **141 passed in 26.32s**（Python `3.12.15`，0 failed）；另以独立环境实测 Python `3.13.1` → **141 passed in 30.51s**
- **构建产物与元数据校验**：`uv build` → 成功生成 `memdock-0.3.2.tar.gz`（`1,286,107` 字节）与 `memdock-0.3.2-py3-none-any.whl`（`122,034` 字节）；`twine check` 双产物均 **PASSED**
- **CI 矩阵验证**（前置提交 `cb335d7`，Run `#51311645120`）：`ubuntu-latest`（`3.11`/`3.12`/`3.13`）与 `windows-latest`（`3.12`）均 `success`；`macos-latest`（`3.12`）因 GitHub arm64 Runner 容量排队 15 分钟未被分配而取消（非代码问题）

| 迭代项 | 验证内容 | 结论 |
| --- | --- | --- |
| **双语 README Hero 与 PyPI 兼容** | 居中 Hero + 深浅色 SVG Logo + 单行 6 徽章 + 锚点导航 + `demo.gif`；移除 Mermaid 改为 2x PNG 架构图（EN/ZH 深浅色共 4 张）；全部链接与图片改为绝对 URL；次要客户端与运维恢复命令 `<details>` 折叠 | **通过**：33×2 URL 零相对路径/零缺失；`readme-renderer` GFM 模拟渲染通过（保留全部 9 张图、4 组折叠与 10 个代码块）；上线资源全部 HTTP 200 |
| **CI 配置优化** | `paths-ignore`、`permissions: contents: read`、仅 PR 取消并发运行、5 组合精简矩阵 | **通过**：`pyyaml` 校验通过，GitHub Actions 实测生成精确 5 矩阵任务 |
| **社区规范与打包元数据** | `CODE_OF_CONDUCT.md`（Contributor Covenant v2.1，对齐 `SECURITY.md` 私有上报）、`.github/ISSUE_TEMPLATE/config.yml`（引流至 Discussions，`has_discussions=True`）、`pyproject.toml` 新增 Python 3.13 classifier | **通过**：`pyyaml`、`twine check`、`tests/test_repo_hygiene.py`、`tests/test_v16_features.py` |

---

## 7. `0.4.0`（V1.7）个人总控、全局摘要、人脉管理与多源导入验收记录

- **日期**：2026-12-26
- **版本**：`0.4.0`（V1.7 M1 + M2；运行期依赖保持仅 `mcp>=2.4.0,<3`；零新增第三方依赖）
- **交付范围**：完整落地 [V1.7 设计规范](superpowers/specs/2026-12-25-v1-7-hub-people-dream-import-design.md) 的两大里程碑——M1（`SessionCapabilities`、`mode="hub"`、外置 `people/` 隔离反链、`user/digest/`、离线 `overview` / `dream-audit`、`admin` 恢复对齐与 Antigravity 钩子加固）与 M2（`notion`/`json`/`memory-file`/`people-markdown`/`people-csv` 多源只读导入、`--link-people` 确定性挂载、源指纹幂等增量同步与跨层原地 `--update-existing` 写前备份回滚）。
- **全量回归**：`uv run --no-sync pytest -v` → **235 passed**（0 failed；原有 141 项全量回归 + 新增 94 项 V1.7 测试全绿）；`tests/test_repo_hygiene.py` 与 `tests/test_bundled_sync.py` 4/4 PASSED。

| 里程碑 / 模块 | 验证用例 | 核心验收结论 |
| --- | --- | --- |
| **M1：配置扩展与 `SessionCapabilities`** | `tests/test_v17_config_and_capabilities.py` | `[people]`/`[digest]`/`people_access`/`hub_clients*` 100% 向后兼容；`in_repo` 禁止与 `people/` 重叠；`SessionCapabilities` 与 `parse_hub_card_id` 边界严密。 |
| **M1：外置 `people/` 与 `user/digest/`** | `tests/test_v17_people_and_digest.py`、`tests/test_guards_and_writer.py` | 不可变 `p_xxxx`/`d_xxxx` 主键、别名/消歧加权检索与 `status:inactive` 找回、隔离感知动态反链零跨空间泄露、`SECRET_DETECTED` 写前拦截、被删人脉不阻塞旧事卡正文编辑。 |
| **M1：MCP `mode="hub"` 与路径锁定** | `tests/test_v17_hub_server.py` | 严格 3 工具 + 8 键契约；无工作区纯聊天启动、空库 `bindings=[]` 容忍、复合 ID `space/m_xxxx`（含 `p_`/`d_` 开头空间名）、共享 `space_id` 路径锁定防 `people_access` 越权提权、单坏卡容错。 |
| **M1：`memdock hub` CLI、Hook 与 `verify`** | `tests/test_v17_hub_cli_and_hooks.py`、`tests/test_bundled_sync.py` | 独立 Hub / `--attach` / `--global-snippet` 三态闭环；`config.toml` 无损透传与失败回滚；`mem_write_gate.py` 省略 `layer` 仍触发 `"force_ask"`，与模板字节一致。 |
| **M1：离线 `overview` / `dream-audit` / `admin`** | `tests/test_v17_overview_dream_and_admin.py` | `overview --write-catalog` 脱敏且拒绝 symlink 覆盖；`dream-audit` 全程只读检出 6 类事项；`doctor`/`trash restore`/`backups restore --target-kind` 全对齐。 |
| **M2：多源导入、`--link-people` 与增量同步** | `tests/test_v17_importers.py`、`tests/test_cli_and_import.py`、`tests/test_migrate_and_benchmark.py` | 5 种新格式 + UTF-8-SIG/GB18030 CSV + 多行 PEM 密钥拦截 + 跨层原地 `--update-existing` 写前备份与原子回滚 + 同名歧义报告；`stage_legacy_memory()` 零破坏兼容。 |

---

## 8. `0.4.1` 补丁修复验收记录

- **日期**：2026-12-26
- **版本**：`0.4.1`（基于 `0.4.0` / `b8ce354` 增量修复；运行期依赖保持仅 `mcp>=2.4.0,<3`）
- **修复内容**：`memdock curate` 只读双闸告警与 `force_ask` 提示（不改 `config.toml`、保留 `memory-hub-curation` 兼容性）、`people-csv`/`people-markdown` `|`/`｜` 多值拆分与 `--link-people` 命中、人物核验 `identity_verified_as_of` 与 `status` 对齐（导入器保守推导 + 保留占位符与自由文本告警 + `PeopleStore` 显式 `hint` + EN/ZH 规则/模板/Schema 同步）。
- **验证结论**：全量 `pytest` **243 passed in 47.25s**（`b8ce354` 回归）；`uv tool install --force --no-cache` 实装端到端冒烟通过（`verify` `[ALIGNED] checked=1 issues=0`、`doctor` `[HEALTHY]`、`overview`/`dream-audit` 口径一致、154 卡 `bench` 冷启动 `33.085 ms` / 查询 P50 `1.645 ms` / P95 `1.727 ms` / `consistent_results=true`）。
