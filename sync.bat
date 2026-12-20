@echo off
chcp 65001 >nul
set "SYNC_SELF=%~f0"
set "SYNC_DIR=%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command "[Console]::InputEncoding=[Console]::OutputEncoding=$OutputEncoding=[System.Text.UTF8Encoding]::new($false); $c=[System.IO.File]::ReadAllText($env:SYNC_SELF,[System.Text.Encoding]::UTF8); &([scriptblock]::Create($c.Substring($c.LastIndexOf('#__PS_START__'))))"
exit /b %errorlevel%
#__PS_START__
# ============================================================================
#  Git 双端同步与历史瘦身工具 (sync.bat)
#  架构说明：前 6 行为纯 ASCII 批处理启动器，彻底规避 Windows cmd.exe 在
#           chcp 65001 下读取 UTF-8 中文批处理时的字节偏移错位 Bug；
#           主体由 PowerShell 按 UTF-8 原生解析执行。
#  设计原则：
#    1. 日常同步（[1]/[2]）禁止强推，冲突/断链优先保护本地与远端数据；
#    2. 需要控制 .git 体积时，使用 [4] 手动截断历史并释放空间；
#    3. [4] 采用显式 lease 校验 + 推送失败自动回滚，保证原子性。
# ============================================================================

$ErrorActionPreference = 'Continue'
Set-Location -LiteralPath $env:SYNC_DIR

function Pause-Return {
    Write-Host ''
    Read-Host '按回车键返回主菜单' | Out-Null
}

function Invoke-GitCapture {
    param([string[]]$GitArgs)
    $out = & git -c core.quotepath=false @GitArgs 2>$null
    return @{
        Code   = $LASTEXITCODE
        Output = $out
    }
}

function Get-CurrentBranch {
    $res = Invoke-GitCapture @('branch', '--show-current')
    if ($res.Code -ne 0 -or [string]::IsNullOrWhiteSpace(($res.Output -join ''))) {
        return $null
    }
    return ($res.Output -join '').Trim()
}

function Test-WorkingTreeDirty {
    $res = Invoke-GitCapture @('status', '--porcelain')
    return ($res.Code -eq 0 -and -not [string]::IsNullOrWhiteSpace(($res.Output -join '')))
}

function Get-CommitCount {
    $res = Invoke-GitCapture @('rev-list', '--count', 'HEAD')
    if ($res.Code -ne 0) { return 0 }
    return [int](($res.Output -join '').Trim())
}

function Show-RepoStorage {
    param([switch]$Compact)
    $lines = & git count-objects -vH 2>&1
    if ($Compact) {
        $lines | Where-Object { $_ -match '^(count|size|in-pack|size-pack):' } | ForEach-Object { Write-Host "  $_" }
    } else {
        $lines | ForEach-Object { Write-Host "  $_" }
    }
}

# 将提交历史截断为最近 Keep 条（保留基准提交的作者、提交者与原始时间）
function Invoke-PruneHistory {
    param(
        [int]$Keep,
        [int]$Skip
    )
    $baseRef = if ($Keep -gt 1) { "HEAD~$Skip" } else { 'HEAD' }

    $tmpMsg = Join-Path $env:TEMP ("git_prune_msg_{0}_{1}.txt" -f $PID, (Get-Random))
    try {
        # 导出基准提交完整提交说明（显式 UTF-8 无 BOM）
        $msgLines = & git log -1 '--format=%B' $baseRef 2>$null
        if ($LASTEXITCODE -ne 0) { return $false }
        [System.IO.File]::WriteAllText($tmpMsg, ($msgLines -join "`n"), [System.Text.UTF8Encoding]::new($false))

        # 读取基准提交的 tree hash 及作者/提交者元数据
        $baseTree = (& git log -1 '--format=%T' $baseRef 2>$null) -join ''
        if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($baseTree)) { return $false }

        $meta = @{
            GIT_AUTHOR_NAME     = (& git log -1 '--format=%an' $baseRef 2>$null) -join ''
            GIT_AUTHOR_EMAIL    = (& git log -1 '--format=%ae' $baseRef 2>$null) -join ''
            GIT_AUTHOR_DATE     = (& git log -1 '--format=%aI' $baseRef 2>$null) -join ''
            GIT_COMMITTER_NAME  = (& git log -1 '--format=%cn' $baseRef 2>$null) -join ''
            GIT_COMMITTER_EMAIL = (& git log -1 '--format=%ce' $baseRef 2>$null) -join ''
            GIT_COMMITTER_DATE  = (& git log -1 '--format=%cI' $baseRef 2>$null) -join ''
        }

        # 临时设置环境变量，确保退出函数后自动还原不污染当前会话
        $savedEnv = @{}
        foreach ($k in $meta.Keys) {
            $savedEnv[$k] = [System.Environment]::GetEnvironmentVariable($k, 'Process')
            [System.Environment]::SetEnvironmentVariable($k, $meta[$k], 'Process')
        }

        try {
            $newRoot = ((& git commit-tree $baseTree.Trim() -F $tmpMsg 2>$null) -join '').Trim()
            if ($LASTEXITCODE -ne 0 -or [string]::IsNullOrWhiteSpace($newRoot)) { return $false }
        } finally {
            foreach ($k in $savedEnv.Keys) {
                [System.Environment]::SetEnvironmentVariable($k, $savedEnv[$k], 'Process')
            }
        }

        if ($Keep -eq 1) {
            # 仅保留 1 条时直接重置 HEAD 到新根提交，兼容任意历史拓扑
            & git reset --hard $newRoot
            return ($LASTEXITCODE -eq 0)
        } else {
            # 保留多条时将 BASE_REF 之后的提交变基到新根提交上并保留原时间；失败自动回滚
            & git rebase --onto $newRoot --committer-date-is-author-date $baseRef
            if ($LASTEXITCODE -ne 0) {
                & git rebase --abort 2>$null | Out-Null
                return $false
            }
            return $true
        }
    } finally {
        if (Test-Path -LiteralPath $tmpMsg) {
            Remove-Item -LiteralPath $tmpMsg -Force -ErrorAction SilentlyContinue
        }
    }
}

# 强制重置本地分支到 origin/$Branch，若因远端瘦身重写则顺带清理本机旧对象
function Invoke-HardReset {
    param(
        [string]$Branch,
        [bool]$Unrelated
    )
    Write-Host "[信息] 正在将本地分支重置为 origin/$Branch ..."
    & git reset --hard "origin/$Branch"
    if ($LASTEXITCODE -ne 0) {
        Write-Host '[错误] 重置失败。'
        Pause-Return
        return
    }
    if ($Unrelated) {
        Write-Host '[信息] 正在清理本机过期的旧历史对象以释放空间...'
        & git reflog expire --expire=now --all
        & git gc --prune=now
    }
    Write-Host '[完成] 已同步至 GitHub 最新版本。'
    Write-Host ''
    & git -c core.quotepath=false log --oneline -n 10
    Pause-Return
}

# ============================================================================
#  [1] 拉取最新（支持常规快进、自动暂存拉取、分叉变基，以及瘦身重同步）
# ============================================================================
function Invoke-Pull {
    Write-Host ''
    $br = Get-CurrentBranch
    if (-not $br) { return }

    Write-Host '[信息] 正在从远端 origin 获取最新状态...'
    & git fetch --prune origin
    if ($LASTEXITCODE -ne 0) {
        Write-Host '[错误] 获取远端状态失败，请检查网络或远端配置。'
        Pause-Return
        return
    }

    & git rev-parse --verify "origin/$br" 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[错误] 远端分支 origin/$br 不存在。"
        Pause-Return
        return
    }

    $isDirty = Test-WorkingTreeDirty
    $ahead = 0
    $behind = 0
    $unrelated = $false

    & git merge-base HEAD "origin/$br" 2>$null | Out-Null
    if ($LASTEXITCODE -ne 0) {
        # 无共同祖先：通常是另一台电脑执行了 [4] 手动清理历史
        $unrelated = $true
    } else {
        $ahead = [int](((& git rev-list --count "origin/$br..HEAD" 2>$null) -join '').Trim())
        $behind = [int](((& git rev-list --count "HEAD..origin/$br" 2>$null) -join '').Trim())
    }

    # 情况 A：远端历史已被另一台电脑瘦身重写（无共同祖先）
    if ($unrelated) {
        Write-Host '[信息] 检测到远端历史已被重写（例如另一台电脑执行了手动清理历史）。'
        & git diff --quiet "origin/$br" HEAD 2>$null
        $treeDiff = ($LASTEXITCODE -ne 0)

        if (-not $isDirty -and -not $treeDiff) {
            Write-Host '[信息] 本地文件内容与 GitHub 完全一致（仅提交历史已精简）。'
            $confirm = Read-Host '是否同步为精简后的远端历史并清理本机旧缓存？输入 y 确认，直接回车取消'
            if ($confirm -ieq 'y') {
                Invoke-HardReset -Branch $br -Unrelated $true
            }
            return
        }

        Write-Host ''
        Write-Host '[警告] 本地文件内容与精简后的 GitHub 快照存在差异！'
        if ($treeDiff) {
            Write-Host '[警告] 远端与本地最新提交之间的文件差异：'
            & git -c core.quotepath=false diff --stat "origin/$br" HEAD
            Write-Host ''
        }
        if ($isDirty) {
            Write-Host '[警告] 本地存在未提交修改或未跟踪文件：'
            & git -c core.quotepath=false status -s
            Write-Host ''
        }
        Write-Host '[警告] 强制同步将丢弃上述已跟踪文件的本地差异及未推送提交！'
        Write-Host '       （未跟踪文件默认保留，但若与远端同名会被覆盖）'
        Write-Host '       请先手动备份需要保留的文件，再决定是否覆盖。'
        $confirm = Read-Host '输入大写 YES 确认用远端覆盖本地，直接回车取消'
        if ($confirm -ceq 'YES') {
            Invoke-HardReset -Branch $br -Unrelated $true
        }
        return
    }

    # 情况 B：常规历史，但工作区存在未提交改动或未跟踪文件
    if ($isDirty) {
        Write-Host '[警告] 检测到本地存在未提交修改或未跟踪文件：'
        & git -c core.quotepath=false status -s
        Write-Host ''
        Write-Host '  [1] 自动暂存并拉取（推荐：拉取后自动恢复本地修改）'
        Write-Host '  [2] 强制重置为远端（丢弃已跟踪文件的本地未提交修改）'
        Write-Host '  [0] 取消返回菜单'
        $dchoice = Read-Host '请选择 [0-2]'
        if ($dchoice -eq '1') {
            Write-Host '[信息] 正在执行 git pull --rebase --autostash ...'
            & git pull --rebase --autostash origin $br
            if ($LASTEXITCODE -ne 0) {
                Write-Host '[错误] 拉取或变基出现冲突，请手动解决冲突，或运行 git rebase --abort 取消。'
            } else {
                Write-Host '[完成] 已拉取最新版本并恢复本地修改。'
            }
            Write-Host ''
            & git -c core.quotepath=false status -sb
            Pause-Return
        } elseif ($dchoice -eq '2') {
            $confirm = Read-Host '输入 y 确认丢弃本地未提交修改，直接回车取消'
            if ($confirm -ieq 'y') {
                Invoke-HardReset -Branch $br -Unrelated $false
            }
        }
        return
    }

    # 情况 C：工作区干净且本地与远端完全一致
    if ($behind -eq 0 -and $ahead -eq 0) {
        Write-Host "[完成] 当前已是最新状态，与 origin/$br 完全一致。"
        Pause-Return
        return
    }

    # 情况 D：远端无新提交，仅本地有未推送提交
    if ($behind -eq 0) {
        Write-Host '[信息] 远端没有新提交。'
        Write-Host "[警告] 本地有 $ahead 条未推送的提交。"
        Write-Host '       建议使用 [2] 安全推送 上传，或选择以下操作：'
        Write-Host "  [1] 丢弃本地 $ahead 条提交并强制对齐远端"
        Write-Host '  [0] 返回主菜单（推荐）'
        $achoice = Read-Host '请选择 [0-1]'
        if ($achoice -eq '1') {
            Invoke-HardReset -Branch $br -Unrelated $false
        }
        return
    }

    # 情况 E：本地无未推送提交，直接安全快进合并
    if ($ahead -eq 0) {
        Write-Host "[信息] 正在快进合并远端 $behind 条新提交..."
        & git merge --ff-only "origin/$br"
        if ($LASTEXITCODE -ne 0) {
            Write-Host '[错误] 快进合并失败。'
        } else {
            Write-Host '[完成] 已同步至 GitHub 最新版本。'
        }
        Write-Host ''
        & git -c core.quotepath=false log --oneline -n 10
        Pause-Return
        return
    }

    # 情况 F：双端均有各自新提交
    Write-Host "[警告] 本地有 $ahead 条未推送提交，远端有 $behind 条新提交。"
    Write-Host '  [1] 变基合并到远端之上（推荐：保留双端修改）'
    Write-Host "  [2] 强制重置为远端（丢弃本地 $ahead 条未推送提交）"
    Write-Host '  [0] 取消返回菜单'
    $pchoice = Read-Host '请选择 [0-2]'
    if ($pchoice -eq '1') {
        & git rebase "origin/$br"
        if ($LASTEXITCODE -ne 0) {
            Write-Host '[错误] 变基出现冲突，请手动解决后继续，或执行 git rebase --abort 取消。'
        } else {
            Write-Host '[完成] 已将本地提交变基合并到最新版本。'
        }
        Pause-Return
    } elseif ($pchoice -eq '2') {
        Invoke-HardReset -Branch $br -Unrelated $false
    }
}

# ============================================================================
#  [2] 安全推送（先校验远端是否断链 -> 预览并提交 -> 遇远端更新先变基 -> 普通推送）
# ============================================================================
function Invoke-Push {
    Write-Host ''
    $br = Get-CurrentBranch
    if (-not $br) { return }

    # 关键门禁：先联网检查远端是否被另一台电脑瘦身重写，避免先往断链旧历史上提交
    Write-Host "[信息] 正在检查远端 origin/$br 状态..."
    & git fetch --prune origin
    if ($LASTEXITCODE -ne 0) {
        Write-Host '[错误] 连接远端失败，请检查网络后再推送。'
        Pause-Return
        return
    }

    & git rev-parse --verify "origin/$br" 2>$null | Out-Null
    $hasRemote = ($LASTEXITCODE -eq 0)
    if ($hasRemote) {
        & git rev-parse --verify HEAD 2>$null | Out-Null
        if ($LASTEXITCODE -eq 0) {
            & git merge-base HEAD "origin/$br" 2>$null | Out-Null
            if ($LASTEXITCODE -ne 0) {
                Write-Host '[错误] 检测到另一台电脑重写了远端历史（无共同祖先）。'
                Write-Host '       为保护数据，本次未提交也未修改你的本地文件。'
                Write-Host '       请先核对或备份本地变更，再执行 [1] 拉取最新 同步历史。'
                Pause-Return
                return
            }
        }
    }

    if (Test-WorkingTreeDirty) {
        Write-Host '[信息] 待提交的本地变更如下：'
        & git -c core.quotepath=false status -s
        Write-Host ''
        $msg = Read-Host '请输入提交备注（支持中文，直接回车自动使用时间戳）'
        if ([string]::IsNullOrWhiteSpace($msg)) {
            $msg = 'sync_' + (Get-Date -Format 'yyyy-MM-dd_HH:mm')
        } else {
            $msg = $msg.Trim()
        }

        Write-Host '[信息] 正在暂存并提交本地变更...'
        & git add -A
        if ($LASTEXITCODE -ne 0) {
            Write-Host '[错误] git add 执行失败。'
            Pause-Return
            return
        }
        & git diff --cached --quiet
        if ($LASTEXITCODE -ne 0) {
            & git commit -m $msg
            if ($LASTEXITCODE -ne 0) {
                Write-Host '[错误] git commit 提交失败。'
                Pause-Return
                return
            }
        }
    } else {
        Write-Host '[信息] 本地工作区干净，正在检查是否有未推送提交...'
    }

    if ($hasRemote) {
        $behind = [int](((& git rev-list --count "HEAD..origin/$br" 2>$null) -join '').Trim())
        if ($behind -gt 0) {
            Write-Host "[警告] 远端有 $behind 条来自另一台电脑的新提交。"
            Write-Host '[信息] 正在将你的提交变基到远端最新提交之上...'
            & git rebase "origin/$br"
            if ($LASTEXITCODE -ne 0) {
                Write-Host '[错误] 变基发生冲突！已中止推送以防覆盖远端数据。'
                Write-Host '       请手动解决冲突后继续，或执行 git rebase --abort 撤销变基。'
                Pause-Return
                return
            }
        }
        $ahead = [int](((& git rev-list --count "origin/$br..HEAD" 2>$null) -join '').Trim())
        if ($ahead -eq 0) {
            Write-Host '[完成] 没有需要推送的内容，本地与远端已同步。'
            Pause-Return
            return
        }
    }

    Write-Host "[信息] 正在推送到 origin/$br ..."
    & git push -u origin $br
    if ($LASTEXITCODE -ne 0) {
        Write-Host '[错误] 推送失败，请检查网络或上方报错信息。'
    } else {
        Write-Host '[完成] 推送成功！'
    }
    Write-Host ''
    & git -c core.quotepath=false log --oneline -n 10
    Pause-Return
}

# ============================================================================
#  [3] 查看最近提交记录与 .git 对象占用体积
# ============================================================================
function Invoke-ViewHistory {
    Write-Host ''
    Write-Host '[信息] 最近提交记录（最多显示 20 条）：'
    & git -c core.quotepath=false log --oneline -n 20
    Write-Host ''
    Write-Host '[信息] 本地 .git 对象存储占用：'
    Show-RepoStorage
    Pause-Return
}

# ============================================================================
#  [4] 手动清理 Git 历史记录（保留最近 N 条 + 显式 lease + 失败自动回滚）
# ============================================================================
function Invoke-PruneMenu {
    Write-Host ''
    $br = Get-CurrentBranch
    if (-not $br) { return }

    # 门禁 1：工作区必须干净
    if (Test-WorkingTreeDirty) {
        Write-Host '[错误] 工作区存在未提交改动，禁止清理历史。'
        Write-Host '       请先使用 [2] 安全推送 提交，或手动清理改动后再试。'
        & git -c core.quotepath=false status -s
        Pause-Return
        return
    }

    # 门禁 2：联网校验远端状态并锁定 REMOTE_HEAD，防止 IDE 后台 fetch 绕过 lease
    Write-Host '[信息] 正在联网核对远端状态...'
    & git fetch --prune origin
    if ($LASTEXITCODE -ne 0) {
        Write-Host '[错误] 无法连接远端，离线状态下禁止执行历史清理。'
        Pause-Return
        return
    }

    $remoteHead = $null
    & git rev-parse --verify "origin/$br" 2>$null | Out-Null
    if ($LASTEXITCODE -eq 0) {
        $remoteHead = ((& git rev-parse "origin/$br" 2>$null) -join '').Trim()
        & git merge-base HEAD "origin/$br" 2>$null | Out-Null
        if ($LASTEXITCODE -ne 0) {
            Write-Host '[错误] 远端历史与本地不一致，请先执行 [1] 拉取最新。'
            Pause-Return
            return
        }
        $behind = [int](((& git rev-list --count "HEAD..origin/$br" 2>$null) -join '').Trim())
        if ($behind -gt 0) {
            Write-Host "[错误] 远端还有 $behind 条未拉取的提交。"
            Write-Host '       请先执行 [1] 拉取最新，防止清理掉另一台电脑的修改。'
            Pause-Return
            return
        }
    }

    $total = Get-CommitCount
    Write-Host "[信息] 当前提交总数: $total"
    Write-Host '[信息] 当前 .git 存储占用：'
    Show-RepoStorage -Compact
    Write-Host ''

    $keepInput = Read-Host '请输入要保留的最近提交条数（直接回车默认保留 3 条，最少 1 条）'
    if ([string]::IsNullOrWhiteSpace($keepInput)) {
        $keepInput = '3'
    } else {
        $keepInput = $keepInput.Trim()
    }

    if ($keepInput -notmatch '^[1-9][0-9]*$') {
        Write-Host "[错误] 输入无效，请输入大于等于 1 的正整数：$keepInput"
        Pause-Return
        return
    }
    $keep = [int]$keepInput

    if ($total -le $keep) {
        Write-Host "[信息] 当前提交总数（$total）已不超过 $keep 条，无需清理。"
        Pause-Return
        return
    }

    # 门禁 3：验证 HEAD~SKIP 存在，且保留区间内不含合并提交
    $skip = $keep - 1
    if ($keep -gt 1) {
        & git rev-parse --verify "HEAD~$skip" 2>$null | Out-Null
        if ($LASTEXITCODE -ne 0) {
            Write-Host "[错误] 历史中存在非线性合并结构，无法按主干回退 $skip 步。"
            Write-Host '       建议输入 1（合并为单条最新快照）或输入更小的保留条数。'
            Pause-Return
            return
        }
        $merges = [int](((& git rev-list --merges --count "HEAD~$skip..HEAD" 2>$null) -join '').Trim())
        if ($merges -gt 0) {
            Write-Host "[错误] 最近 $keep 条提交中包含合并提交（merge commit）。"
            Write-Host '       建议输入 1（合并为单条最新快照）或减少保留条数。'
            Pause-Return
            return
        }
    }

    Write-Host ''
    Write-Host "[警告] 此操作将永久删除更早的历史提交，仅保留最近 $keep 条记录！"
    Write-Host '       将会重写 GitHub 远端历史（使用显式 --force-with-lease 保护）。'
    Write-Host '       说明：仅回收历史版本中已删除/被覆盖的旧文件体积，当前最新文件本身不会变小。'
    Write-Host '       清理完成后，另一台电脑下次同步时直接选 [1] 拉取最新 即可自动对齐。'
    Write-Host ''
    $confirm = Read-Host '请输入大写 YES 确认清理历史，直接回车取消'
    if ($confirm -cne 'YES') {
        Write-Host '[信息] 已取消操作。'
        Pause-Return
        return
    }

    # 记录原 HEAD，一旦远端推送失败立即原子回滚本地分支
    $oldHead = ((& git rev-parse HEAD 2>$null) -join '').Trim()

    $ok = Invoke-PruneHistory -Keep $keep -Skip $skip
    if (-not $ok) {
        Write-Host '[错误] 本地历史截断失败，仓库未被修改也未推送。'
        Pause-Return
        return
    }

    # 使用显式 lease 推送（锁定 fetch 时的 REMOTE_HEAD，防后台 fetch 绕过校验）
    Write-Host "[信息] 正在将精简后的历史安全推送到 origin/$br ..."
    if ([string]::IsNullOrWhiteSpace($remoteHead)) {
        & git push -u origin $br
    } else {
        & git push "--force-with-lease=refs/heads/${br}:${remoteHead}" origin $br
    }

    if ($LASTEXITCODE -ne 0) {
        Write-Host '[错误] 远端推送失败（可能远端刚有新提交、网络异常或分支开启了保护）。'
        if (-not [string]::IsNullOrWhiteSpace($oldHead)) {
            Write-Host "[信息] 正在自动回滚本地分支到清理前状态（$oldHead）..."
            & git reset --hard $oldHead 2>$null | Out-Null
        }
        Write-Host '[信息] 本地分支已安全恢复原状，未造成任何数据丢失。'
        Pause-Return
        return
    }

    # 清空本地 reflog 并立即 GC，真正释放被截断旧历史占用的磁盘空间
    Write-Host '[信息] 正在清理本地 reflog 并压缩回收磁盘空间...'
    & git reflog expire --expire=now --all
    & git gc --prune=now
    Write-Host ''
    Write-Host "[完成] 已将历史精简为最近 $keep 条并同步至 GitHub！"
    Write-Host '[信息] 清理后的 .git 存储占用：'
    Show-RepoStorage -Compact

    # 检查是否存在其他分支/标签/stash 可能钉住旧对象
    $extraRefs = & git for-each-ref '--format=%(refname)' refs/heads refs/tags refs/stash 2>$null |
        Where-Object { $_ -and ($_ -ine "refs/heads/$br") }
    if ($extraRefs) {
        Write-Host '[提示] 检测到本地还有其他分支、标签或 stash，可能会继续保留部分旧对象。'
    }

    Write-Host ''
    & git -c core.quotepath=false log --oneline
    Pause-Return
}

# ============================================================================
#  [5] 仅清理本地 .git 缓存（安全整理，不改写提交历史与 reflog）
# ============================================================================
function Invoke-CleanCache {
    Write-Host ''
    Write-Host '[信息] 正在清理本地 .git 缓存（不改写提交历史）...'
    & git gc --prune=now
    if ($LASTEXITCODE -ne 0) {
        Write-Host '[错误] git gc 执行失败。'
    } else {
        Write-Host '[完成] 本地缓存清理完毕。'
        Show-RepoStorage -Compact
    }
    Pause-Return
}

# ============================================================================
#  启动检查与主菜单循环
# ============================================================================
if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Write-Host '[错误] 未检测到 Git，请确认已安装并加入系统 PATH。'
    Read-Host '按回车键退出' | Out-Null
    exit 1
}

& git rev-parse --is-inside-work-tree 2>$null | Out-Null
if ($LASTEXITCODE -ne 0) {
    Write-Host '[错误] 当前目录不是有效的 Git 仓库。'
    Read-Host '按回车键退出' | Out-Null
    exit 1
}

while ($true) {
    Clear-Host
    $br = Get-CurrentBranch
    if (-not $br) {
        Write-Host '============================================'
        Write-Host '  Git 双端同步与历史瘦身工具'
        Write-Host '============================================'
        Write-Host '[警告] 当前仓库处于游离 HEAD 或未完成的变基/合并状态。'
        Write-Host '       请先手动处理完毕后，再使用本工具。'
        Write-Host ''
        & git -c core.quotepath=false status -sb
        Write-Host ''
        Read-Host '按回车键退出' | Out-Null
        exit 1
    }

    $commitCount = Get-CommitCount
    Write-Host '============================================'
    Write-Host '  Git 双端同步与历史瘦身工具'
    Write-Host "  当前分支: $br   提交总数: $commitCount"
    Write-Host '============================================'
    Write-Host '  [1] 拉取最新        （从 GitHub 同步到本地）'
    Write-Host '  [2] 安全推送        （提交并推送到 GitHub）'
    Write-Host '  [3] 查看历史与体积  （查看提交记录与 .git 占用）'
    Write-Host '  [4] 手动清理历史    （仅保留最近 N 条并瘦身）'
    Write-Host '  [5] 清理本地缓存    （仅执行 git gc，不改历史）'
    Write-Host '  [0] 退出'
    Write-Host '============================================'

    $choice = Read-Host '请输入选项 [0-5] 并按回车'
    if ($null -eq $choice) { exit 0 }
    switch ($choice.Trim()) {
        '1' { Invoke-Pull }
        '2' { Invoke-Push }
        '3' { Invoke-ViewHistory }
        '4' { Invoke-PruneMenu }
        '5' { Invoke-CleanCache }
        '0' { exit 0 }
        default { }
    }
}
