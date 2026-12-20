# MemDock 操作手册（Memory Hub V1.3）

本手册面向本机 Windows + Antigravity 环境，说明 `MemDock` 的验证命令、三方目录隔离配置、工作区插件接入、查询过滤与外部守卫契约、离线运维恢复命令（`memdock-admin`），以及 `BlazeBrain` 阶段 4 试运行与回退步骤。

> **安全边界**：在完成 IDE 联调与备份确认前，保持 `config.toml` 默认只读（`read_only = true`）。不要修改 `C:\Users\15680\Documents\BlazeBrain\02 Areas\Memory\` 冻结原件，不要将 `memory-hub` 放入全局 `mcp_config.json`。

---

## 1. 环境与实测命令

仓库依赖 Python 3.11+ 与 `uv` 管理（依赖定义见 [pyproject.toml](file:///C:/Users/15680/Documents/MemDock/pyproject.toml)）。所有命令行均在仓库根目录 `C:\Users\15680\Documents\MemDock` 执行：

```powershell
# 1) 同步虚拟环境与可编辑安装（注册 memdock-server / memdock-migrate / memdock-bench / memdock-bind / memdock-admin）
uv sync

# 2) 运行全量单元与端到端 stdio 测试
uv run --no-sync pytest -v

# 3) 运行合成沙箱性能微测（154 张合成卡、10 个中文查询词、40 轮重复）
uv run --no-sync python -m memdock.benchmark --card-count 154 --repeats 40 --json
# （执行 uv sync 后也可直接使用：uv run memdock-bench --card-count 154 --repeats 40 --json）

# 4) 对旧库执行严格只读盘点（不改源目录、不输出卡片正文）
uv run --no-sync python -m memdock.migrate inspect --source "C:\Users\15680\Documents\BlazeBrain\02 Areas\Memory" --json

# 5) 演练迁移（dry-run 不建目录、不写文件）
uv run --no-sync python -m memdock.migrate stage --source "<LEGACY_MEMORY_DIR>" --target "<MEMORY_HOME>\spaces\work" --space-id work --dry-run --json

# 6) 手工启动 MCP stdio 服务（正常项目会话；建议设置 PYTHONUTF8=1）
$env:PYTHONUTF8 = "1"
uv run --no-sync python -m memdock.server --memory-home "<MEMORY_HOME>" --workspace "<WORKSPACE_ROOT>"

# 7) 手工启动 MCP stdio 服务（显式画像整理会话）
$env:PYTHONUTF8 = "1"
uv run --no-sync python -m memdock.server --memory-home "<MEMORY_HOME>" --mode profile_curation --allowed-spaces "work,family"
```

> **Windows 编码与入口说明**：`memdock-bind` 生成的 `mcp_config.json` 默认使用 `<REPO>\.venv\Scripts\python.exe -m memdock.server` 并注入 `"env": {"PYTHONUTF8": "1"}`，避免 Windows 默认代码页导致的 UTF-8 解码异常及未重新 `uv sync` 时的脚本垫片缺失问题。`uv sync` 会将 `memdock-server`、`memdock-migrate`、`memdock-bench`、`memdock-bind`、`memdock-admin` 全部注册到 `.venv\Scripts\`。

可选参数说明（以 `uv run --no-sync python -m memdock.server --help` 为准）：
- `--memory-home`：独立记忆库根目录（也可通过环境变量 `MEMDOCK_HOME` / `MEMORY_HOME` 传入）。
- `--workspace`：显式绑定工作区根（也可通过 `MEMDOCK_WORKSPACE` 传入）；未传时回退至 MCP `Roots`。
- `--host-approval-verified`：仅在宿主已完成写审批链路实测后显式开启；缺失时所有 `mem_write` 拒绝落盘（`APPROVAL_UNVERIFIED`）。
- `--write-policy`（`ask_all` / `ask_delete_only` / `auto`）：由受信任宿主启动配置显式传入；传入后与 `--host-approval-verified` 一样满足写策略闸门。
- `--short-card-chars`（默认 `4000`）/ `--full-budget-chars`（默认 `12000`）：控制 `mem_read` 自动大纲与预算保护阈值。

---

## 2. 三方目录分离、配置与外部守卫契约

三方目录必须物理分离，互不嵌套：

1. **代码仓库**：`C:\Users\15680\Documents\MemDock`（仅代码、测试、模板与文档，不存放个人记忆）。
2. **独立记忆库 `<MEMORY_HOME>`**：建议位于仓库与业务工作区之外，例如 `<USER_DATA>\MemDockHome\`。
   - `<MEMORY_HOME>\config.toml`：唯一授权配置。
   - `<MEMORY_HOME>\spaces\<space_id>\`：各空间受管卡片目录（仅扫描直系子目录 `L0_Active/`、`L0_Closed/`、`L0/`、`L1/`、`L2/`；忽略 `MEMORY_INDEX.md`、`L1_CATALOG.md`、隐藏文件及 `private/`）。
   - `<MEMORY_HOME>\user\profile.md`：顶层用户画像（仅 `profile_curation` 会话可增量修改）。
   - `<MEMORY_HOME>\private\locks\` / `<MEMORY_HOME>\private\trash\` / `<MEMORY_HOME>\private\backups\`（及 `private\backups\config\`）：服务内部锁、可恢复回收站与写前/配置备份（不向 Agent 暴露路径）。
3. **业务工作区 `<WORKSPACE_ROOT>`**：各项目目录（如工作、家庭、投资），通过 `[[bindings]]` 精确一对一映射到 `space_id`。

复制模板 [config.example.toml](file:///C:/Users/15680/Documents/MemDock/templates/config.example.toml) 至 `<MEMORY_HOME>\config.toml` 并替换占位符（或直接使用第 3 节 `memdock-bind` 维护）：

- **双闸只读保护**：
  - 顶层 `read_only = true` 与目标 `[profile].read_only = true` 或 `[[bindings]].read_only = true` 默认均开启。
  - **只有当顶层与目标两道闸同时为 `false`，且服务启动时满足写审批校验（`--host-approval-verified` 或显式 `--write-policy`），写入才会放行。**
  - 若同一 `space_id` 绑定多个工作区，其 `read_only`、`allowed_extra_fields`、`guard_command`、`guard_timeout_seconds` 必须完全一致，否则以 `SPACE_UNBOUND` 拒绝加载。
- **`allowed_extra_fields`**：按空间声明额外允许 `mem_write` 修改的 frontmatter 字段白名单（例如 `["project", "scope_id", "owner", "review_due", "fact_status", "evidence_status", "authority"]`）；系统保护字段（如 `id`、`space_id`、`layer`、`version`、`path`、`updated`、`approved`、`scope`）始终禁止改写。
- **`guard_command` / `guard_timeout_seconds`（外部守卫契约）**：
  - 可选 fail-closed 外部守卫命令（默认超时 `10` 秒）。服务端以如下参数调用：
    `--space-id <id> --space-root <path> --card <path> --action <create|update|delete>`
  - 一旦配置，守卫缺失、返回非 `0`、输出非法 UTF-8 或超时，均拒绝落盘（`GUARD_FAILED`）并触发自动回滚。
  - **删除动作契约（必读）**：执行 `delete` 时，服务端会先将卡片移至 `private/trash/`，再把 `--card` 指向回收站中的临时文件调用守卫；因此自定义守卫必须在开头显式放行删除动作：`if action == "delete": return 0`（参考内置模板 [work_l0_guard.py](file:///C:/Users/15680/Documents/MemDock/templates/guards/work_l0_guard.py)）。若守卫对 `delete` 返回非 `0`，服务端会自动将卡片从回收站还原。

---

## 3. 本机 Antigravity 接入方式（`memdock-bind`）

> **为何不放全局 `~/.gemini/config/mcp_config.json`？**
> 1. 全局配置会让所有无关仓库、临时目录甚至敏感工作区自动拉起记忆服务，扩大暴露面；
> 2. 不同项目需要绑定不同 `--workspace`（或依赖不同工作区 `Roots`），全局单例无法保证“未绑定工作区拒绝访问”的最小权限边界；
> 3. 画像整理需要独立的 `--mode profile_curation --allowed-spaces ...` 授权会话，不应与普通项目会话混用。

> **重要（Antigravity 真机实测防撞车规则）**：Antigravity 的插件名与 MCP 服务名共用全局命名空间。**每个接入工作区必须使用全局唯一的插件目录名、插件 `name`、MCP 服务键名和钩子名**（例如 `memory-hub-blazebrain` / `blazebrain`、`memory-hub-family` / `family`），切勿在多个工作区复用同一个 `memory-hub` 名称。

### 3.1 绑定普通项目工作区：`memdock-bind bind`

```powershell
# 绑定新工作区（自动维护 config.toml + 备份原配置 + 建空间目录 + 生成唯一插件与 PreToolUse 守卫）
uv run --no-sync python -m memdock.bind bind `
  --memory-home "C:\Users\15680\Documents\MemoryHome" `
  --workspace "<WORKSPACE_ROOT>" `
  --space-id "<SPACE_ID>" `
  --read-only true `
  --write-policy ask_delete_only `
  --allowed-extra-fields "project,scope_id,owner" `
  --guard-timeout-seconds 10 `
  --json
```

常用可选参数：
- `--memdock-repo <dir>`：MemDock 仓库路径（默认自动推断当前包所在仓库）。
- `--guard-command <tok>`：可选外部守卫命令（支持重复传入或逗号分隔，例如 `--guard-command python --guard-command C:\path\work_l0_guard.py`）。
- `--allow-update`：允许更新已存在的绑定（未传入且已绑定时拒绝覆盖，更新前自动备份至 `private\backups\config\`）。
- `--read-only false`：若顶层 `config.toml` 原为 `read_only = true`，会打 `[WARN]` 并同步翻转为 `false`。

- **运行期空间硬校验**：`PreToolUse` 钩子覆盖 `call_mcp_tool`、`mem_index`、`mem_read`、`mem_write`，每次调用自动核对宿主 `workspacePaths` 与 `--expected-space` / `--expected-server`，任何跨空间错配直接 `deny` 拒绝。
- **分级写确认策略（`--write-policy`）**：
  - `ask_delete_only`（推荐默认）：`create` / `update` 免系统确认弹窗（由写前备份 `private\backups\`、乐观锁和外部守卫兜底），仅 `delete` 强制弹出 `force_ask` 确认框；
  - `ask_all`：所有写入均强制弹窗；
  - `auto`：增删改均免弹窗（**画像整理会话除外，始终强制弹窗**）。

### 3.2 绑定专用画像整理工作区：`memdock-bind curate`

新建一个独立空目录（例如 `MemoryHub-Curation\`），使用 `curate` 生成专用整理插件（**不修改 `config.toml`**）：

```powershell
uv run --no-sync python -m memdock.bind curate `
  --memory-home "C:\Users\15680\Documents\MemoryHome" `
  --workspace "<CURATION_WORKSPACE_ROOT>" `
  --allowed-spaces "work,family" `
  --read-only true `
  --write-policy ask_all `
  --json
```

- 整理会话中 `mem_index` / `mem_read` 仅返回授权空间的候选 `profile_hint` 短句与不透明来源版本凭据，不暴露跨项目正文与路径；`mem_write` 仅允许增量更新 `user/profile.md`。无论何种 `--write-policy`，画像整理钩子始终强制 `force_ask` 弹窗。会话关闭后授权立即失效。

### 3.3 全量对齐巡检：`memdock-bind verify`

```powershell
uv run --no-sync python -m memdock.bind verify --memory-home "C:\Users\15680\Documents\MemoryHome" --json
```

检查所有 `[[bindings]]` 的工作区目录存在性、插件/服务名唯一性、`mcp_config.json` 中 `--workspace`/`--memory-home`/`--write-policy` 参数一致性、`hooks.json` 的 `matcher` 覆盖度与对齐参数、Python 与钩子脚本存在性及 `rules\AGENTS.md`。返回退出码：`0` 对齐（`aligned: true`），`2` 存在漂移（`aligned: false`）。

---

## 4. `mem_index` 查询语法与前缀过滤

`mem_index(query=..., layer=..., limit=..., cursor=...)` 支持空格分隔的关键词检索及以下结构化前缀过滤器（大小写不敏感，子串匹配，支持与自由文本关键词 `AND` 组合）：

| 前缀 | 匹配字段 | 示例 |
| --- | --- | --- |
| `project:<值>` | frontmatter 中的 `project` 或 `scope_id` | `project:Alpha` |
| `scope:<值>` | frontmatter 中的 `scope_id` 或 `scope_type` | `scope:team_core` |
| `tag:<值>` | frontmatter 中的 `tags` 列表 | `tag:预算` |

行为说明：
- `query` 与 `layer` 均为空时：仅返回活跃 `L0` 卡片；首页（`offset=0`）同时附带 `profile_entry`（若存在）。
- 仅传入前缀过滤（无自由文本词）且未指定 `layer` 时：在所有活跃层（`L0`/`L1`/`L2`）中筛选匹配卡片。
- 同时传入自由文本词与前缀过滤时：先按前缀过滤，再要求所有自由文本词均命中标题、标签/元数据或正文，按相关性得分与 `updated` 排序。

---

## 5. 离线运维与恢复工具：`memdock-admin`

> **安全边界**：`memdock-admin` 是**严格离线的人工运维 CLI**，绝不会作为 MCP 工具暴露给 Agent。

所有子命令支持 `--json`（UTF-8 输出，日志走 `stderr`）：

```powershell
# 1) 健康诊断（config.toml 有效性、读写闸状态、FROZEN 哨兵、锁文件 PID 存活状态、回收站/备份计数与插件对齐）
#    退出码：0 = healthy，2 = unhealthy
uv run --no-sync python -m memdock.admin doctor --memory-home "<MEMORY_HOME>" --json

# 2) 查看可恢复回收站（private/trash/*.md，按删除时间倒序，读取 .meta.json 边车元数据）
uv run --no-sync python -m memdock.admin trash list --memory-home "<MEMORY_HOME>" --json

# 3) 从回收站按原始路径恢复卡片（必须存在 .meta.json 边车；目标已存在时须显式加 --force，覆盖前自动备份）
uv run --no-sync python -m memdock.admin trash restore --memory-home "<MEMORY_HOME>" --file "<TRASH_MD_NAME>" --json
# 覆盖既有文件时追加：--force

# 4) 查看写前备份列表（private/backups/ 及 private/backups/config/ 下的 .md，按 mtime 倒序）
uv run --no-sync python -m memdock.admin backups list --memory-home "<MEMORY_HOME>" --json

# 5) 将单份备份恢复到受管目录路径（仅接受单段 .md 文件名；目标已存在时须加 --force，覆盖前另存新备份；load_card 校验失败自动回滚）
uv run --no-sync python -m memdock.admin backups restore `
  --memory-home "<MEMORY_HOME>" `
  --file "<BACKUP_MD_NAME>" `
  --space-id "<SPACE_ID>" `
  --rel-path "L0/<CARD_ID>.md" `
  --force `
  --json

# 6) 清理已确认死亡 PID 的陈旧锁文件（保留活进程及无法判定 PID 的锁；加 --force 强制清空全部 *.lock）
uv run --no-sync python -m memdock.admin unlock --memory-home "<MEMORY_HOME>" --json

# 7) 在人工确认磁盘数据一致后解除冻结哨兵（移除 private/locks/FROZEN）
uv run --no-sync python -m memdock.admin unfreeze --memory-home "<MEMORY_HOME>" --json
```

> 执行 `uv sync` 后，可将上述命令前缀简写为 `uv run memdock-admin`。

---

## 6. IDE 联调复核项与残留进程检查

在变更写权限、升级插件或调整宿主配置后，建议在 Antigravity 中复核：

1. **三工具可见性与对齐**：确认每个已绑定工作区仅暴露其专属服务下的 `mem_index`、`mem_read`、`mem_write` 三个工具，且 `memdock-bind verify` 输出 `aligned: true`。
2. **纯 `MCP Roots` 与多窗口冲突**（如后续去掉显式 `--workspace`）：确认未绑定目录与多根歧义返回 `SPACE_UNBOUND`；双窗口携旧 `base_version` 更新返回 `VERSION_CONFLICT`。
3. **关闭 IDE 无常驻进程确认**：完全退出 Antigravity 后执行：
   ```powershell
   Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match "memdock[.-]server" } | Select-Object ProcessId, CommandLine
   ```

---

## 7. `BlazeBrain` 阶段 4 切换、应急止写与回退步骤

1. **目录边界**：`C:\Users\15680\Documents\BlazeBrain\02 Areas\Memory\` 全程**冻结为只读原件**，绝不做双向同步或原位改写；`人脉关系` 与 `04 Archives归档/` **保留在原地**。
2. **紧急止写**：立即将 `<MEMORY_HOME>\config.toml` 顶层 `read_only` 改回 `true`（或移除工作区 `.agents\plugins\memory-hub-blazebrain\`）。
3. **单条误改/误删恢复**：使用第 5 节 `memdock-admin trash list/restore` 或 `memdock-admin backups list/restore` 离线恢复并核对。
4. **冻结核查与解冻**：若发生回滚失败触发 `FROZEN`，先运行 `memdock-admin doctor` 查看 `frozen_reason` 与锁状态，核对目标卡片与 `private\backups\` 快照无误后再执行 `memdock-admin unfreeze`（及必要的 `memdock-admin unlock`）。
5. **整体回退**：断开插件挂载，保留原只读备份 `02 Areas/Memory/` 与 `<MEMORY_HOME>` 副本快照供人工审计，不覆盖原库。
