# 归档、校验与重试

## 确定目标与导入类型

以下命令在当前安装的 ReqComp 源码目录运行。从业务仓库运行 `codex mcp get reqcomp --json`，可在配置的启动参数中找到 `--directory` 后的源码目录。在业务仓库中执行时可使用 `uv --directory <ReqComp 源码绝对路径> run --locked reqcomp ...`。切换目录前将 DOCX 和临时产物路径转为绝对路径，并用 `reqcomp health`（经 uv 运行）核对有效数据目录。使用 MCP 交叉查询时，对照 MCP 的 `health`，确认与 CLI 访问同一数据目录。没有已初始化数据库时，仅在已核对的目标目录执行 `db init`。

优先使用业务仓库已绑定的项目 ID，否则通过 `project resolve` 按唯一项目名称或稳定 ID 查找。创建时可使用好记的唯一标识作为 ID，后续同样可以用它查找。查不到或同名时核对已有项目，只有明确首次接入且应建立独立业务知识范围时才创建，以后沿用 ID。已上线的业务可以从本次文档开始收录。

```text
uv run --locked reqcomp project resolve <项目标识> --json
uv run --locked reqcomp project create --id <长期项目ID> --name "<项目名称>" --json
uv run --locked reqcomp document list --project <项目ID> --json
uv run --locked reqcomp document history <文档ID> --project <项目ID> --json
```

新增功能使用新逻辑文档。新版原文档使用原 Document ID 并生成文档修订。另发独立变更文档修改历史功能时使用新的 Document ID，用分析关系和候选需求修订连接历史。文档名和时间不足以判断类型，仍有歧义时先确认。

```text
uv run --locked reqcomp document import "<DOCX路径>" --project <项目ID> --json
uv run --locked reqcomp document import "<新版DOCX路径>" --project <项目ID> --document <原文档ID> --json
uv run --locked reqcomp analysis source <解析快照ID> --project <项目ID> --json
```

只执行与本次类型匹配的一条 `document import`。保存返回的逻辑文档 ID、原件修订 ID 和解析快照 ID。通过 `analysis source` 获取已校验结构路径、原文目标及本地图像路径。用本机工具读取该快照的结构和图片。归档图片按摘要命名，如果查看器需要扩展名，按清单中的媒体类型复制已校验的图片到获授权的临时目录后打开。对照原件识别排版与图表信息，必要时用本地只读查看器查原件。

## 查询、组装和入库

历史查询可使用 MCP `search_requirements`、`get_requirement_context`、`get_open_issues`、`get_evidence`、`get_analysis_history`，或用 CLI 查询并回查具体修订。CLI 查看规则、约束及验收条件的历史或某条修订时，使用对应的 `--kind`。

```text
uv run --locked reqcomp requirement search "<相关词>" --project <项目ID> --json
uv run --locked reqcomp requirement history <逻辑实体ID> --project <项目ID> --json
uv run --locked reqcomp requirement show <逻辑实体ID> --revision <修订ID> --project <项目ID> --json
uv run --locked reqcomp analysis history --project <项目ID> --document <文档ID> --json
uv run --locked reqcomp analysis schema
```

由 Agent 在获授权的临时目录生成正式分析 JSON。以 Schema 为准构建 `analysis_run`、`revisions`、`evidence`，新分析使用 `origin: model`。为本次运行、修订及新实体分配稳定且不碰撞的 ID，同一提交重试时沿用。记录导入类型和详略适当的双轮过程，必要时作为运行附件保存。附件应位于 `--workspace` 内，使用相对路径并附 SHA-256。工作文件留在本地，原始 DOCX 按 CLI 归档，用户无须准备中间 JSON。

在 `analysis_run.ingest` 保存 `primary_snapshot_id`、`review`、`findings` 和 `diagnostics`。复核 `mode` 按实际情况填写 `independent_agent` 或 `same_agent`，`notes` 记录复核发现和局限，`history_review` 说明检索范围与结果。诊断填写 `message` 和 `severity`（`info`、`warning` 或 `error`），有确切目标位置时填写 `target_id`。历史关系按[分析参考](analysis.md#和历史需求交叉检查)填写。

```text
uv run --locked reqcomp analysis validate "<分析JSON路径>" --project <项目ID> --workspace "<临时目录>" --json
uv run --locked reqcomp analysis import "<分析JSON路径>" --project <项目ID> --workspace "<临时目录>" --json
uv run --locked reqcomp analysis history --project <项目ID> --run <运行ID> --json
```

核对运行、文档和修订，以及代表性候选和原文证据。已有项目可能保有确认版，导入的新修订处于待审状态。仅在用户作出确认后，才进入相应人工审核流程。导入以本次规定的需求分析和证据记录为范围。

## 失败和恢复

- 原件无法归档或解析时，保留错误和位置。需要更多本地诊断时可执行 `uv run --locked python -m reqcomp.adapters.parsing "<DOCX路径>" --out "<全新临时目录>"` 查看 `diagnostics.json`。获得可读原件后再按同一项目及文档归属归档。
- 分析校验失败时读取错误，回到真实快照、角色和历史修订核对后再修改草稿。归档原件与分析提交分两步完成，分析失败时沿用已归档文档修订和解析快照。
- 导入回包缺失时先按运行 ID 查询是否已写入。重发时使用同一份 JSON、引用附件和运行 ID。若历史候选已前进，重新读取最新修订并按语义更新未入库的草稿，然后再次校验。已入库的分析及其修订用后续记录补充，保留原提交。
- 文件无法恢复、项目或文档身份冲突、证据无法可靠定位时，说明已完成的步骤、失败位置和需要确认或补充的资料。报告实际写入结果。

## 汇报与首次绑定

按本次运行汇报项目名称、长期 Project ID、文档名、Document ID、Document Revision ID、运行 ID、首次新增的逻辑需求数、已有需求的变更候选数、补充和重复数、开放问题与冲突数。说明第二轮方式、重要解析诊断、需优先确认的业务问题和失败项。按本次关系及实体计数，避免把项目历史总量或规则、验收条件的修订数当成新增需求数。

首次接入时，找到 ReqComp 源码中的 `templates/agents-reqcomp.md`，将该段内容合入业务仓库的 `AGENTS.md`，把占位符替换为长期 Project ID。没有修改该业务仓库的授权时提供绑定片段。后续文档和修订沿用这一绑定。
