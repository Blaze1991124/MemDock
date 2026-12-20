# MemDock 操作手册（Memory Hub V1.3）

本手册面向本机 Windows + Antigravity 环境，说明 `MemDock` 的验证命令、三方目录隔离配置、工作区插件接入、IDE 联调清单，以及 `BlazeBrain` 阶段 4 试运行与回退步骤。

> **安全边界**：在完成 IDE 联调与备份确认前，保持 `config.toml` 默认只读（`read_only = true`）。不要修改 `C:\Users\15680\Documents\BlazeBrain` 原库，不要将 `memory-hub` 放入全局 `mcp_config.json`。

---

## 1. 环境与实测命令

仓库依赖 Python 3.11+ 与 `uv` 管理（依赖定义见 [pyproject.toml](file:///C:/Users/15680/Documents/MemDock/pyproject.toml)）。所有命令行均在仓库根目录 `C:\Users\15680\Documents\MemDock` 执行：

```powershell
# 1) 同步虚拟环境与可编辑安装（注册 memdock-server / memdock-migrate / memdock-bench）
uv sync

# 2) 运行全量单元与端到端 stdio 测试
uv run pytest -v

# 3) 运行合成沙箱性能微测（154 张合成卡、10 个中文查询词、40 轮重复）
uv run memdock-bench --card-count 154 --repeats 40 --json

# 4) 对旧库执行严格只读盘点（不改源目录、不输出卡片正文）
uv run memdock-migrate inspect --source "C:\Users\15680\Documents\BlazeBrain\02 Areas\Memory" --json

# 5) 演练迁移（dry-run 不建目录、不写文件）
uv run memdock-migrate stage --source "<LEGACY_MEMORY_DIR>" --target "<MEMORY_HOME>\spaces\work" --space-id work --dry-run --json

# 6) 手工启动 MCP stdio 服务（正常项目会话）
uv run memdock-server --memory-home "<MEMORY_HOME>" --workspace "<WORKSPACE_ROOT>"

# 7) 手工启动 MCP stdio 服务（显式画像整理会话）
uv run memdock-server --memory-home "<MEMORY_HOME>" --mode profile_curation --allowed-spaces "work,family"
```

可选参数说明（以 `uv run memdock-server --help` 为准）：
- `--memory-home`：独立记忆库根目录（也可通过环境变量 `MEMDOCK_HOME` / `MEMORY_HOME` 传入）。
- `--workspace`：显式绑定工作区根；未传时回退至 MCP `Roots`。
- `--host-approval-verified`：仅在宿主已完成逐次写审批弹窗实测后显式开启；缺失时所有 `mem_write` 拒绝落盘（`APPROVAL_UNVERIFIED`）。
- `--short-card-chars`（默认 `4000`）/ `--full-budget-chars`（默认 `12000`）：控制 `mem_read` 自动大纲与预算保护阈值。

---

## 2. 三方目录分离与 `<MEMORY_HOME>/config.toml` 配置

三方目录必须物理分离，互不嵌套：

1. **代码仓库**：`C:\Users\15680\Documents\MemDock`（仅代码、测试、模板与文档，不存放个人记忆）。
2. **独立记忆库 `<MEMORY_HOME>`**：建议位于仓库与业务工作区之外，例如 `<USER_DATA>\MemDockHome\`。
   - `<MEMORY_HOME>\config.toml`：唯一授权配置。
   - `<MEMORY_HOME>\spaces\<space_id>\`：各空间受管卡片目录（仅扫描直系子目录 `L0_Active/`、`L0_Closed/`、`L0/`、`L1/`、`L2/`；忽略 `MEMORY_INDEX.md`、`L1_CATALOG.md`、隐藏文件及 `private/`）。
   - `<MEMORY_HOME>\user\profile.md`：顶层用户画像（仅 `profile_curation` 会话可增量修改）。
   - `<MEMORY_HOME>\private\locks\` / `<MEMORY_HOME>\private\trash\` / `<MEMORY_HOME>\private\backups\`：服务内部锁、回收站与写前备份（不向 Agent 暴露路径）。
3. **业务工作区 `<WORKSPACE_ROOT>`**：各项目目录（如工作、家庭、投资），通过 `[[bindings]]` 精确一对一映射到 `space_id`。

复制模板 [config.example.toml](file:///C:/Users/15680/Documents/MemDock/templates/config.example.toml) 至 `<MEMORY_HOME>\config.toml` 并替换占位符：

- **双闸只读保护**：
  - 顶层 `read_only = true` 与目标 `[profile].read_only = true` 或 `[[bindings]].read_only = true` 默认均开启。
  - **只有当顶层与目标两道闸同时为 `false`，且服务启动时满足宿主逐次审批校验（`--host-approval-verified`），写入才会放行。**
  - 若同一 `space_id` 绑定多个工作区，其 `read_only`、`allowed_extra_fields`、`guard_command`、`guard_timeout_seconds` 必须完全一致，否则以 `SPACE_UNBOUND` 拒绝加载。
- **`allowed_extra_fields`**：按空间声明额外允许 `mem_write` 修改的 frontmatter 字段白名单（例如 `["project", "scope_id", "owner", "review_due", "fact_status", "evidence_status", "authority"]`）；系统保护字段（如 `id`、`layer`、路径字段）始终禁止改写。
- **`guard_command` / `guard_timeout_seconds`**：可选 fail-closed 外部守卫命令（默认超时 `10` 秒）。一旦配置，守卫缺失、返回非 0 或超时均拒绝落盘（`GUARD_FAILED`）。仓库附带可选参考守卫 [work_l0_guard.py](file:///C:/Users/15680/Documents/MemDock/templates/guards/work_l0_guard.py)（纯标准库，校验 L0 卡片大小、待办数与无进展约束，退出码 `0` 放行 / `2` 拦截）。

---

## 3. 本机 Antigravity 接入方式

> **为何不放全局 `~/.gemini/config/mcp_config.json`？**
> 1. 全局配置会让所有无关仓库、临时目录甚至敏感工作区自动拉起记忆服务，扩大暴露面；
> 2. 不同项目需要绑定不同 `--workspace`（或依赖不同工作区 `Roots`），全局单例无法保证“未绑定工作区拒绝访问”的最小权限边界；
> 3. 画像整理需要独立的 `--mode profile_curation --allowed-spaces ...` 授权会话，不应与普通项目会话混用。

### 3.1 普通项目工作区插件（推荐使用 `memdock-bind` 一键绑定）

> **重要（Antigravity 真机实测防撞车规则）**：Antigravity 的插件名与 MCP 服务名共用全局命名空间。**每个接入工作区必须使用全局唯一的插件目录名、插件 `name`、MCP 服务键名和钩子名**（例如 `memory-hub-blazebrain` / `blazebrain`、`memory-hub-family` / `family`），切勿在多个工作区复用同一个 `memory-hub` 名称。

推荐使用内置一键绑定工具自动生成并校验对齐，避免手工复制出错：

```powershell
# 1. 绑定新工作区（自动写 config.toml + 建空间目录 + 生成唯一插件与 PreToolUse 对齐守卫）
uv run python -m memdock.bind bind `
  --memory-home "C:\Users\15680\Documents\MemoryHome" `
  --workspace "<WORKSPACE_ROOT>" `
  --space-id "<SPACE_ID>" `
  --read-only true `
  --write-policy ask_delete_only

# 2. 全量巡检所有已绑定工作区，确认 0 重名冲突、0 路径漂移
uv run python -m memdock.bind verify --memory-home "C:\Users\15680\Documents\MemoryHome"
```

- **运行期空间硬校验**：`PreToolUse` 钩子覆盖 `mem_index`、`mem_read`、`mem_write` 全部三工具，每次调用自动核对宿主 `workspacePaths` 与 `--expected-space` / `--expected-server`，任何跨空间错配直接 `deny` 拒绝。
- **分级写确认策略（`--write-policy`）**：
  - `ask_delete_only`（推荐默认）：`create` / `update` 免系统确认弹窗（由写前备份 `private\backups\`、乐观锁和外部守卫兜底），仅 `delete` 强制弹出 `force_ask` 确认框；
  - `ask_all`：所有写入均强制弹窗；
  - `auto`：增删改均免弹窗。

### 3.2 专用 `MemoryHub-Curation` 整理工作区

需要汇总跨空间通用偏好（`user_profile`）时，新建一个独立空目录（例如 `MemoryHub-Curation\`），将 [templates/curation-plugin/](file:///C:/Users/15680/Documents/MemDock/templates/curation-plugin) 复制为 `.agents\plugins\memory-hub-curation\`：

- 替换 `mcp_config.json` 中 `<MEMDOCK_REPO_PATH>`、`<MEMORY_HOME>` 及 `--allowed-spaces "<SPACE_1,SPACE_2>"`。
- 替换 `hooks.json` 中的 `<MEMDOCK_REPO_PATH>/templates/workspace-plugin/hooks/mem_write_gate.py` 为真实绝对路径（复用同一 `force_ask` 钩子）。
- 整理会话中 `mem_index` / `mem_read` 仅返回授权空间候选 `profile_hint` 短句与不透明来源版本凭据，不暴露跨项目正文与路径；`mem_write` 仅允许增量更新 `user/profile.md`。会话关闭后授权立即失效。

---

## 4. IDE 联调实测清单

在向任何真实记忆数据开放写入前，必须在 Antigravity 中对**沙箱测试空间**逐项完成以下真机核验：

1. **三工具可见性与 `MCP Roots` 实测**：
   - 在已绑定沙箱工作区确认仅出现 `mem_index`、`mem_read`、`mem_write` 三个工具；
   - 去掉显式 `--workspace` 参数测试 Antigravity 是否真实下发 `MCP Roots`，以及是否与 `[[bindings]]` 精确匹配；在未绑定目录与多根歧义场景确认返回 `SPACE_UNBOUND`。
2. **`PreToolUse` 弹窗拦截与差异展示红线**：
   - 触发一次 `mem_write`（如 `create` / `update`），核实对话中先展示目标 ID、动作、理由/依据与完整 before/after diff；
   - 核实 Antigravity 实际弹出 `force_ask` 确认框且 `reason` 字段清晰可读（无截断丢失关键动作/ID）；
   - 点击拒绝/取消，确认磁盘文件字节级未变化且 Agent 不声称已保存。
3. **宿主文件工具隔离确认**：
   - 验证普通项目工作区内模型不会（且优先受规则与宿主策略约束不能）直接读写 `<MEMORY_HOME>` 文件或跨空间目录绕过 MCP。
4. **双窗口并发冲突与重启验证**：
   - 窗口 A/B 同时读到同一 `version`；A 更新成功后 B 携带旧 `base_version` 写入必须返回 `VERSION_CONFLICT`；重启 IDE 后新会话仍可 `mem_index` → `mem_read` 读回新内容。
5. **关闭 IDE 无常驻进程确认**：
   - 完全退出 Antigravity 后，执行 PowerShell 检查确认无残留 `memdock-server` / `uv` 子进程：
     ```powershell
     Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match "memdock-server" } | Select-Object ProcessId, CommandLine
     ```

---

## 5. `BlazeBrain` 阶段 4 试运行、备份切换与回退步骤

仅在用户完成第 4 节真机联调并明确授权后执行：

1. **确认冻结与目录边界**：
   - `C:\Users\15680\Documents\BlazeBrain\02 Areas\Memory\` 全程**冻结为只读原件**，绝不做双向同步或原位改写。
   - `人脉关系` 与 `04 Archives归档/` **保留在原地**，不属于 `MemDock` 首版托管范围，不迁入 `<MEMORY_HOME>`。
2. **完整备份**：
   - 备份 `02 Areas/Memory/` 到独立只读归档位置，并记录 `git -C "C:\Users\15680\Documents\BlazeBrain" status --short` 确认为空。
3. **只读核对与副本暂存（Stage）**：
   - 先运行 `uv run memdock-migrate inspect --source "C:\Users\15680\Documents\BlazeBrain\02 Areas\Memory" --json` 核对数量（154 份 Markdown = 20 L0 + 132 L1 + 2 份索引，异常列表为空）。
   - 执行 `stage --dry-run` 确认待复制 `152` 张卡片、补写 `152` 个确定性 ID（格式 `m_<sha256(space_id:rel_posix)[:8]>`）、跳过 `MEMORY_INDEX.md` 与 `L1_CATALOG.md`、不生成空白 `L2/`。
   - 经用户确认空间归属映射后，将选定空间卡片复制到空目录 `<MEMORY_HOME>\spaces\work\`（不改动原库）。工具自动执行 `load_card` 与 `ScanIndexBackend` 校验，确认 0 重复 ID 且 109 张非当前 L1 不会进入活跃检索。
4. **只读试运行 → 逐级放开写入**：
   - 初期保持 `config.toml` 中 `read_only = true` 挂载到真实 IDE 工作区做回归检索（确认 `L0_Active`、`L0_Closed`、`L1` 当前有效与历史过滤符合预期，且未确认归属的卡片不进入单项目空间）。
   - 用户确认试运行无误及备份完备后，才可手动将顶层 `read_only` 与目标空间 `read_only` 改为 `false`，并加上 `--host-approval-verified`。
5. **回退步骤**：
   - **紧急止写**：立即将 `<MEMORY_HOME>\config.toml` 顶层 `read_only` 改回 `true`（或移除工作区 `.agents\plugins\memory-hub\`）。
   - **单条误改恢复**：由用户离线从 `<MEMORY_HOME>\private\trash\` 或 `<MEMORY_HOME>\private\backups\` 核对并恢复对应卡片（服务端不提供恢复工具）。
   - **整体回退**：断开插件挂载，保留原只读备份 `C:\Users\15680\Documents\BlazeBrain\02 Areas\Memory\` 与 `<MEMORY_HOME>` 副本快照供人工审计，不覆盖原库。
