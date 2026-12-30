# SQLite 持久化与 CLI 数据管理

ReqComp 以项目为范围保存原件、解析快照、证据、需求修订、人工审核以及实现与测试历史。数据库用 Python 自带的 SQLite 接口。用户数据根目录由 `REQCOMP_DATA_DIR` 指定，也可沿用平台默认目录。

## SQLite 表结构

| 表 | 数据与约束 |
| --- | --- |
| `projects`、`documents`、`document_revisions` | 项目、逻辑文档和不可变原件。文档和修订都有项目复合主键。原件修订外键固定逻辑文档和归档资源。文档索引按项目和逻辑文档查询历史。 |
| `parse_snapshots`、`parse_targets`、`snapshot_assets` | 解析快照绑定原件修订。元素与图片出现位置用项目、快照、对象类型和对象 ID 定位。图片资源索引保留解析文件中使用的相对路径，并映射到存储对象。 |
| `resources` | 以相对路径为主键，SHA-256 唯一，另存文件字节数。内容相同的文件可共用一个对象，各项目仍拥有独立索引和访问范围。 |
| `analysis_runs`、`analysis_inputs`、`analysis_artifacts` | 分析运行绑定具体解析快照及归档文件。项目内运行 ID 唯一并保留输入内容指纹，同 ID、同内容可重试，内容不同返回冲突。 |
| `entities`、`entity_revisions` | 逻辑身份由项目、类型及逻辑 ID 确定。项目内修订 ID 唯一，修订序号按逻辑实体唯一。前版外键还核对同一身份。部分唯一索引约束每项逻辑实体最多有一个当前确认版。 |
| `assertions`、`evidence`、`evidence_links` | 断言来源可筛选，证据用复合外键核对项目、原件修订、解析快照和目标。每个断言的证据按引用顺序保存。反查以项目和证据 ID 索引。 |
| `entity_links` | 记录固定修订之间的相关、拆分与合并关系。出边和入边均可查，关联的两端必须同项目。 |
| `review_events`、`review_replacements`、`review_evidence` | 审核事件由插入序号确定重放顺序。替代版本和解决依据由项目内外键约束。修订上的审核与解决状态是查询投影。 |
| `implementation_events`、`implementation_acceptance`、`implementation_assertions`、`implementation_invalidations` | 追加实现、测试和重新评估事件，保存具体需求修订、验收与断言覆盖、操作者和状态变化。失效关系指向同项目、同需求修订的记录。同一项目内记录 ID 幂等。 |

类型特有的字段，例如业务分支、冲突分方和验收方法，保存在完整的 Pydantic 修订 JSON。筛选和完整性需要的字段及关系同时映射为带约束的列和关系表。这些表由同一事务写入。[Schema 定义](../src/reqcomp/adapters/storage/schema.py)

## 版本、连接与事务

- `PRAGMA application_id` 标识 ReqComp 数据库，`PRAGMA user_version` 记录版本，当前为 2。`db init` 可重复运行。V1 升级在写入前创建一致性备份，再在事务中增加追溯表。应用标识不匹配、包含未知数据或版本过新的数据库会返回错误。
- 每个用例独立打开并关闭连接，核对 `foreign_keys=ON`。读取使用只读事务。活动库启用 WAL，读取可以和写入并行。写入使用 `BEGIN IMMEDIATE`、5 秒锁等待和 SQLite 的 `FULL` 同步级别。并发写入由 SQLite 串行化。
- 分析导入，候选追加，人工确认、拒绝和解决问题都在单一写事务中完成。Core 在拿到写锁后加载状态并执行原有规则。确认新版产生的两条审核事件、状态变化及当前版切换同时提交。
- 大文件放在 `objects/<摘要前两位>/<完整 SHA-256>`。文件写入同一数据目录的暂存路径，复查摘要和大小，再使用不覆盖已有对象的发布操作。SQLite 提交失败时，在写锁仍持有且事务明确未提交的情况下清理本次发布的文件。进程被强制关闭时可能留下未引用对象。重试可以认领摘要一致的文件，备份以数据库中的资源索引作为文件清单。

Core 的 `Management` 接收 `Store.transaction()` 和读原文的函数。事务内的 `Repository` 提供项目、文档历史、候选和审核写入，以及证据、关联和检索查询。SQLite 适配器接管事务及投影的存取，Core 负责业务校验和审核判断。[Core 接口](../src/reqcomp/core/management.py) · [连接与事务](../src/reqcomp/adapters/storage/sqlite.py)

## CLI 命令

所有涉及单个项目的操作使用明确的项目 ID。项目列表、数据库管理和整目录备份在数据根目录范围执行。查询可用 `--json`，需求列表默认显示逻辑 ID、具体修订、状态和摘要。

| 用途 | 命令 |
| --- | --- |
| 初始化、查看数据库 | `db init`、`db status` |
| 创建、列出、查看项目 | `project create --id ID --name NAME`、`project resolve SELECTOR`、`project list`、`project show --project ID` |
| 归档、列出文档、看原件历史 | `document import FILE --project ID`、`document list --project ID`、`document history DOCUMENT_ID --project ID`。导入新版原件时指定 `--document DOCUMENT_ID`。 |
| 导入已有分析 | `analysis import FILE --project ID`。归档模式可指定 `--create-project`，输入须携带相同项目 ID，已有项目的名称也须与归档一致。引用的源文件和分析附件相对于 `--workspace`，默认是当前目录。 |
| 正式分析与增量历史 | `analysis schema`、`analysis source SNAPSHOT_ID --project ID`、`analysis validate FILE --project ID`、`analysis history --project ID`。历史可按运行、文档、文档修订或相关实体修订过滤。校验只读，入库用 `analysis import`。 |
| 列出、检索、查看和追溯需求 | `requirement list`、`search`、`show`、`history`。查看某个历史版本用 `show ENTITY_ID --revision REVISION_ID`。业务规则等类型可通过 `--kind` 查询。 |
| 追加候选 | `requirement append REVISION_JSON --project ID`。文件是一条完整的正式修订，携带逻辑 ID、新修订 ID、递增序号和上一修订引用。 |
| 证据和未决项 | `evidence show EVIDENCE_ID --project ID` 核对原件摘要后返回对应 XML 节点。 `question list`、`conflict list` 默认列当前开放项，`--all` 查看历史。 |
| 审核 | `review confirm`、`review reject`、`review resolve`。均传入具体修订 ID、项目、操作者和理由。解决时再传 `--decision`，可重复传 `--evidence`。 |
| 实现及测试追溯 | `implementation list --project ID`、`implementation show REQUIREMENT_ID --project ID`，可按状态、文档、运行或需求修订查询。 `implementation record FILE`、`implementation test FILE`、`implementation update FILE` 接收含项目及精确修订的 JSON。 `implementation schema record\|test\|update` 分别输出输入结构。 |
| 整目录备份、恢复 | `backup create NEW_PATH`、`backup restore BACKUP_PATH`。恢复目标由 `REQCOMP_DATA_DIR` 指定，必须是新目录。 |

需求查询的 `current` 视图优先显示确认版，尚无确认版时显示最新待审版。`candidates` 显示待审候选，`history` 包含所有修订。审核、来源、文本等过滤条件对选定视图生效。使用来源筛选时，修订中的任一断言符合即可。可用 `search --id` 精确匹配逻辑 ID，或用 `--related-to REVISION_ID --view history` 查固定版本的双向关系。

迭代查询可加 `--document`、`--document-revision`、`--analysis-run` 或 `--revision`。查看一批刚导入的候选时用 `--view candidates`。再做一次不限迭代的 `current` 查询，核对仍有效的历史要求。

### 本地样本验证

请使用有权处理的文档，按[日常使用手册](quickstart.md)导入。项目、需求和修订编号以本机查询结果为准。

## 中文检索实验

默认分词把连续中文作为较长词段，在这些样本中漏掉大量常用简称。trigram 按连续三个字符索引，本实验中三字符及以上查询与子串结果的 ID 集合一致，一到两字符的 `MATCH` 查询返回空。CLI 采用字面子串，保留短关键词结果，项目、类型、审核状态、来源和关联仍由关系数据筛选。

## 备份恢复和迁移

备份通过 SQLite `Connection.backup()` 取得一致快照，从备份库读取资源清单，并验证 59 个真实归档对象和 98 项证据定位。恢复先在目标同级目录创建暂存副本，执行 `integrity_check`、外键检查、版本检查、逐文件摘要检查和原件回查，再发布到新目录。测试保持一个读取快照，使数据库包含尚未合并的 WAL 提交，仍可在备份中查到该提交。篡改备份中的同长度原件会被 SHA-256 检查拒绝。

关闭写入后可以直接复制完整数据目录。在 Windows、Python 3.13.13 下验证了指向中文目录的 `REQCOMP_DATA_DIR`，两项目统计、需求关系及原文回查与搬迁前一致。备份恢复是完整目录级操作。

## 验证和下一阶段

阶段 06 在 Windows、Python 3.13.13 下通过 39 项测试，覆盖领域与 OOXML 回归、真实样本导入、审核回滚、WAL 备份和中文路径迁移。任务 07.5 补充正式增量导入、实现追溯、V1 迁移和 stdio 写入验证。[交付验证记录](handoff-07.5.md)

迁移前备份在数据目录的 `backups/pre-migration-v1-…`，成功后可从 `db init --json` 的 `migration_backup` 找到。失败时保留原库和已创建的备份，先用 `db status` 查看当前版本。若需恢复，设置 `REQCOMP_DATA_DIR` 为尚不存在的目录，再运行 `backup restore "<预迁移备份路径>"`，回查需求及资源后重试升级。经核对再切换 CLI 和 MCP 指向。[日常操作示例](quickstart.md#7-备份恢复迁移与卸载)
