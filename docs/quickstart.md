# ReqComp 日常使用手册

收到 DOCX 时用 `$reqcomp-ingest` 导入。业务仓库首次接入时绑定稳定的 Project ID，之后照常告诉 Codex 本次要开发哪个接口。ReqComp 提供可回查的业务依据，记录此次实际完成的实现和测试。

## 在 Windows 上安装或迁移

下面的路径和项目 ID 是示例。将路径替换为你的实际位置。从 ReqComp 源码目录打开 PowerShell。

```powershell
$ReqCompSource = 'D:/开发工具/需求伴随'
Set-Location -LiteralPath $ReqCompSource
uv sync --locked
uv run --locked reqcomp health
uv run --locked reqcomp db status
```

Windows 默认数据目录是 `%LOCALAPPDATA%\ReqComp`。已有数据时先看 `db status`，再执行 `db init`。旧库升级前会自动保留完整备份。跨电脑迁移时，在新电脑第一次初始化前先[恢复数据](#7-备份恢复迁移与卸载)。自定义位置时，在执行命令的 PowerShell 设置 `$env:REQCOMP_DATA_DIR = 'D:/需求知识库'`，MCP 安装程序也会记录这个绝对路径。

```powershell
uv run --locked reqcomp db init
uv run --locked pytest
uv run --locked python scripts/install_codex.py
codex mcp get reqcomp --json
```

安装使用 PATH 找到的实际 uv、当前源码目录和 CLI 的数据目录。输出包括用户级 Codex 配置、配置备份和 Skill 的位置。已有不同的同名配置或 Skill 时，安装会提示先核对。设置生效后，在新 Codex 会话中找到 `reqcomp-ingest`，让 Codex 调用 ReqComp 的 `health` 和 `list_projects`。核对 MCP 和 CLI 的数据目录。工具仍未出现时，重新启动 Codex Desktop 后再试。[MCP 配置与权限](mcp.md)

## 1 首次接入已有业务项目

把 DOCX 附在 Codex 消息中，并发送下列提示词。项目名称和 ID 可换成自己的。

> $reqcomp-ingest 导入这份 DOCX。首次接入「优惠券服务」，长期项目 ID 用 coupon-service。这是新逻辑文档。请给出归档、证据、候选需求和高优先级问题的摘要。

Skill 归档原件、读取表格与图片、做两轮分析、校验证据并入库。早期没有收录的需求可随项目日常迭代补进来。首次接入时，经你授权，Agent 把[模板](../templates/agents-reqcomp.md)的一段合入业务仓库原有的 `AGENTS.md`。将模板中的 `<project-id>` 换成返回的固定 ID，保留原仓库约定。让新会话按该 ID 调用 `get_project_overview`，确认看到刚导入的文档。

## 2 已有项目新增功能

> $reqcomp-ingest 把附件作为优惠券服务的新功能文档导入。沿用 AGENTS.md 中的 ReqComp Project ID。请核对相关历史规则并列出新增、补充、重复和冲突。

长期项目 ID 沿用现有绑定。将摘要里的分析运行 ID 填入命令，即可查看历史关系、对应证据和本批候选。

```powershell
$ReqCompProject = 'coupon-service'
$ReqCompRun = '把导入摘要里的分析运行ID粘贴到这里'
uv run --locked reqcomp analysis history --project $ReqCompProject --run $ReqCompRun --json
uv run --locked reqcomp requirement search --project $ReqCompProject --analysis-run $ReqCompRun --view candidates --json
```

## 3 原需求文档出新版

```powershell
uv run --locked reqcomp document list --project $ReqCompProject --json
$ReqCompDocument = '把原文档ID粘贴到这里'
uv run --locked reqcomp document history $ReqCompDocument --project $ReqCompProject --json
```

> $reqcomp-ingest 附件是原需求文档的修订版。沿用 Document ID「粘贴原文档ID」，请归档新版、识别变更候选并保留旧版证据。

对比时用 `requirement history <需求ID> --project <项目ID>` 查各需求修订，再用 `requirement show <需求ID> --revision <修订ID> --project <项目ID>` 定位证据。用 MCP `get_evidence` 或 CLI `evidence show <证据ID> --project <项目ID>` 回查原文。用户确认变更后执行 `review confirm <候选修订ID> --project <项目ID> --actor <人工审核者标识> --reason "<确认理由>"`。

## 4 另发的文档修改历史功能

> $reqcomp-ingest 这份附件是独立的优惠券变更单，修改原有核销规则。请建新 Document ID，核对旧规则和验收条件，能确定为同一需求的用旧逻辑 ID 追加候选。把不确定的关系和冲突列给我。

确认替代范围时，结合文档证据、各方适用场景和固定的修订 ID。影响当前开发的冲突先请产品或开发者判断。确认新修订后，检查上一版实际实现及测试，再按新版差异重新验证并登记。旧版状态和记录仍可查询。

## 5 正常做接口开发

> 实现核销优惠券接口，仅包括状态校验和核销结果。按本仓库的 ReqComp 绑定查验需求及历史规则，发现重大歧义先问我。完成后登记实际实现及测试并给我记录 ID。

开发总结应能看到相关的需求和修订 ID、对本次接口有影响的规则和未决事项、执行的命令及结果、实现和测试的记录 ID，以及登记失败或覆盖不足的情况。写入不可用时，应说明原因，并在修复连接后用同一记录 ID 重试。

## 6 管理完成状态

```powershell
uv run --locked reqcomp implementation list --project $ReqCompProject --status not_implemented --json
uv run --locked reqcomp implementation list --project $ReqCompProject --status unknown --json
uv run --locked reqcomp implementation list --project $ReqCompProject --status partially_implemented --json
uv run --locked reqcomp implementation list --project $ReqCompProject --status implemented --json
uv run --locked reqcomp implementation list --project $ReqCompProject --status verified --json
$ReqCompRequirement = '把需求ID粘贴到这里'
$ReqCompRevision = '把需求修订ID粘贴到这里'
uv run --locked reqcomp implementation show $ReqCompRequirement --project $ReqCompProject --revision $ReqCompRevision --history --json
```

`unknown` 表示收录范围内缺少足够信息，成熟业务可以逐步补录。人工明确知道某个修订尚未开发时，可以登记 `not_implemented`。下例生成带原因的人工修正，重试时使用同一个文件。

```powershell
$ReqCompUpdate = Join-Path $env:TEMP ("reqcomp-update-" + [guid]::NewGuid() + ".json")
$ReqCompUpdateBody = @{
  id = "status-" + [guid]::NewGuid()
  project_id = $ReqCompProject
  requirement_id = $ReqCompRequirement
  revision_id = $ReqCompRevision
  status = 'not_implemented'
  reason = '已核对该修订对应的接口，目前尚未开发'
} | ConvertTo-Json
[IO.File]::WriteAllText($ReqCompUpdate, $ReqCompUpdateBody)
uv run --locked reqcomp implementation update $ReqCompUpdate --json
```

登记实现和实际测试也可分别用 `implementation record` 和 `implementation test`。用 `implementation schema record`、`implementation schema test`、`implementation schema update` 查入参。发现代码变更或验证依据失效时，提交带原因的重新评估，填入要标记失效的历史记录 ID。人工验收须来自实际的用户或验收者。

## 7 备份、恢复、迁移与卸载

```powershell
# 目标目录须尚不存在
$ReqCompBackup = 'D:/备份/ReqComp-2026-12-29'
uv run --locked reqcomp backup create $ReqCompBackup --json
# 先选一个尚不存在的恢复目录
$env:REQCOMP_DATA_DIR = 'D:/恢复/ReqComp'
uv run --locked reqcomp backup restore $ReqCompBackup --json
uv run --locked reqcomp db status --json
```

换电脑时复制源码、锁文件和完整备份，重新安装 uv，再按本页顺序同步依赖、恢复数据、初始化或升级、安装 MCP 和 Skill。恢复目录改为正式位置后，让 CLI 与 MCP 使用同一个绝对路径。源库和旧备份可保留到原件和历史记录回查完成。

迁移失败时，先保留失败提示给出的预迁移备份和原数据目录。在另一个空目录用 `backup restore` 验证预迁移备份和证据。解决故障后再对恢复副本执行 `db init`，核对无误后更新 MCP 和 CLI 指向。[数据管理手册](storage.md)

卸载 MCP 用 `codex mcp remove reqcomp`。仅在确认备份之后无其他配置变更时，才用安装输出中的绝对路径恢复整份配置。下列两处路径替换为安装时记录的实际值。

```powershell
$ReqCompConfig = 'C:/Users/你的用户名/.codex/config.toml'
$ReqCompConfigBackup = 'C:/Users/你的用户名/.codex/config.toml.before-reqcomp-实际备份标识.bak'
Copy-Item -LiteralPath $ReqCompConfigBackup -Destination $ReqCompConfig
```

Skill 可以用下列命令将安装目录移出发现路径。后续执行安装命令即可重装。

```powershell
$ReqCompSkill = Join-Path $env:USERPROFILE '.agents/skills/reqcomp-ingest'
$ReqCompDisabledSkill = Join-Path $env:USERPROFILE ("reqcomp-ingest.disabled-" + [guid]::NewGuid())
Move-Item -LiteralPath $ReqCompSkill -Destination $ReqCompDisabledSkill
```

更新 Skill 时，也可先移走旧目录，再运行安装程序复制新版本。安装、更新、移除后在新会话重新核对发现和健康状态。需求数据保留在独立数据目录中。
