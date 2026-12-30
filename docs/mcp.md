# ReqComp MCP 使用手册

ReqComp 通过本地标准输入输出（stdio）为业务项目提供需求上下文。CLI 和 MCP 使用同一数据目录。默认开放查询；配置开启后可登记具体修订的实现、测试与重新评估。[业务项目 AGENTS.md 模板](../templates/agents-reqcomp.md)

## 在 Windows 上连接 Codex Desktop

在 ReqComp 源码目录运行 `uv sync --locked`，再用 `uv run --locked python scripts/install_codex.py` 安装或核对用户级配置。手工配置可参考下面的 TOML，把三个路径换成本机值。`(Get-Command uv).Source` 可查到 `uv.exe` 的路径。

```toml
[mcp_servers.reqcomp]
command = "C:/Users/your-name/.local/bin/uv.exe"
args = ["--directory", "D:/开发工具/需求 伴随", "run", "--locked", "reqcomp-mcp"]
startup_timeout_sec = 30

[mcp_servers.reqcomp.env]
REQCOMP_DATA_DIR = "D:/产品资料/需求 数据"
REQCOMP_MCP_WRITE = "1"
```

- **全局接入**适用于多个业务项目。把 TOML 加入用户配置 `~/.codex/config.toml`，Windows 上通常是 `$env:USERPROFILE\.codex\config.toml`。如启动环境指定了 `CODEX_HOME`，使用该目录下的 `config.toml`。桌面版、CLI 和 IDE 扩展共享此配置。[Codex 官方 MCP 配置说明](https://developers.openai.com/codex/mcp)
- **项目级接入**可把同一段放到受信任业务项目的 `.codex/config.toml`。配置控制服务从哪里启动。项目的 `AGENTS.md` 另外填写实际 ReqComp 项目 ID，说明 Agent 在何时查需求。个人绝对路径宜留在本机配置中。[Codex 官方配置说明](https://developers.openai.com/codex/config-basic)
- **连接验证**保存配置后重启桌面版，在目标业务项目开启本地会话。可在桌面设置的 MCP 服务器列表或 `/mcp` 中查看服务。从业务项目目录执行 `codex mcp get reqcomp` 可核对登记的命令和参数。请 Agent 调用 `reqcomp` 的 `health` 核对数据根目录，再调用 `list_projects` 和 `get_project_overview` 核对匹配的项目和数据。
- **同一数据目录**CLI 用同一个 `REQCOMP_DATA_DIR` 值。在 PowerShell 中设置 `$env:REQCOMP_DATA_DIR = 'D:/产品资料/需求 数据'` 后，从 ReqComp 仓库运行 `uv run --locked reqcomp db status` 和 `uv run --locked reqcomp project list --json`。
- **故障排查**。找不到启动程序时使用已安装 `uv.exe` 的绝对路径。启动后没有业务数据时检查 `health` 返回的目录、`reqcomp db status` 和项目 ID。数据库缺失时先通过 CLI 选择已有归档目录、初始化空库或恢复备份。`not_found` 表示项目内没有对应 ID 或修订。`invalid_source` 或 `invalid_data` 指向原件定位、快照或资源校验问题。`storage_unavailable` 时核对数据库及资源权限，并查看客户端捕获的服务 stderr。直接在终端启动 `reqcomp-mcp` 时，进程会等待 stdio 协议输入。
- **停用**可在桌面设置中停用或移除服务。全局命令为 `codex mcp remove reqcomp`。若使用项目级配置，删除该项目里的对应 TOML 段。更新项目 `AGENTS.md` 后重启会话。业务数据仍由 ReqComp CLI 管理。

任务 07 用临时配置在 Windows 验证 App Server 工具发现、查询和图片交付。任务 07.5 的正式配置与发现结果另见[交付验证记录](handoff-07.5.md)。[Codex App Server 协议](https://developers.openai.com/codex/app-server/)

## 工具与返回结构

工具发现可查看参数类型、取值和默认值。业务成功结果包含结构化 JSON 和同内容的紧凑文本块，图片按需追加独立 `image` 内容块。所有单项目工具都要求 `project_id`。列表一般使用 `offset`、`limit`，返回 `items`、`total`、`offset`、`limit`、`next_offset`。将 `next_offset` 传回同一个查询可继续读取，为 `null` 时已到末页。使用同一次查询的筛选条件并保留具体修订 ID，避免 CLI 同时更新数据时跨页看到新旧内容。

| 工具 | 主要输入 | 返回 |
| --- | --- | --- |
| `health` | 无 | 运行状态、版本、数据根目录。实库能否读取由业务工具验证。 |
| `list_projects` | `offset`、`limit`，默认 20，上限 40 | 项目 ID 和名称。 |
| `get_project_overview` | `project_id`；可选 `section`、`offset`、`limit`，默认 5，上限 12 | `project`、全历史 `counts`、当前视图按类型和审核状态计数、`documents`、`requirement_titles`、`navigation`。文档显示最新归档的原件修订和解析快照。功能范围来自已保存的需求标题。 |
| `search_requirements` | `project_id`、最多 8 个 `keywords`；可选 `match`、`kind`、`review_status`、`provenance`、`view`，默认 10 条，上限 40 | 候选实体 ID、修订 ID、标题和首条断言摘要、来源、审核状态和匹配位置。 |
| `get_requirement_context` | `project_id`、`requirement_id`；可选 `revision_id`、`kind`、`section`、`detailed`、`text_offset`、分页参数，默认每段 4 条，上限 12 | 当前选择的实体、默认/确认/最新待审修订 ID。`sections` 包含断言、规则分支、关联实体、证据引用、修订列表和使用策略。相关规则与验收条件通过固定版本 ID 继续展开。 |
| `get_evidence` | `project_id`、`evidence_id`；可选 `include_image`、`include_source_xml`、`text_offset`、`text_limit`，文本默认 1,200 字符，上限 3,000 | 原件修订、解析快照、证据选择器、实际原文片段和表格上下文，或图片出现位置、区域、资源状态和原生图片。`validity` 说明原件、快照与定位的验证结果。 |
| `get_document_elements` | `project_id`、`document_revision_id`、1–5 个 `element_ids`；可选 `snapshot_id`、`before`、`after`、`section`、分页和文本参数 | `sections.elements`、`table_cells`、`images`、`diagnostics`。先返回指定元素，再按原件顺序返回同一快照的相邻元素。每侧最多查 5 个相邻元素。默认每段 6 项，上限 12，文本默认 600 字符，上限 3,000。 |
| `get_open_issues` | `project_id`；可按 `kind`、`state`、`review_status`、`requirement_id` 和 `requirement_revision_id` 筛选，默认 8 条，上限 40 | 问题或冲突的修订、审核和开放状态、证据引用及相关需求 ID。`state` 支持 `open`、`closed`、`all`。关闭项包括已解决、拒绝和替代的版本。 |
| `evaluate_requirement_usage` | `project_id`、`requirement_id`；可选 `revision_id`、`kind`、`assertion_ids`，最多 24 个 `task_issues`，问题结果默认 12 条，上限 40 | `core_decision` 含目标、审核状态、使用结论、原因和问题修订；`agent_responsibility` 提醒调用方判断任务相关性。 |
| `get_analysis_history` | `project_id`，可按运行、文档、文档修订或相关实体修订过滤；指定 `run_id` 和 `section` 可翻阅批次详情 | 导入批次摘要，按页读取 `findings` 增量关系或 `diagnostics` 诊断。完整记录可用 CLI 查询。 |
| `get_implementation_status` | `project_id`、`requirement_id`、可选 `revision_id`、`include_history` | 所选修订的进度和覆盖计数；启用历史时用 `offset`、`limit` 翻页。 |
| `list_implementation_statuses` | `project_id`，可按实现状态、文档、文档修订、运行或需求修订缩小范围 | 需求修订的实现状态摘要。 |
| `record_implementation` | `record` 含项目、需求、需求修订、记录 ID 和本次开发内容 | 追加 Agent 自报的实现。 |
| `record_test_evidence` | `record` 含项目、需求、需求修订、记录 ID 和实际测试结果 | 追加测试证据或验证缺口。 |
| `update_implementation_status` | `update` 含项目、需求、需求修订、记录 ID、原因与可选失效记录 | 追加重新评估，Core 根据仍适用的记录重算状态。 |

只读模式有 12 个工具，开启 `REQCOMP_MCP_WRITE=1` 后增加最后三项。设为 `0` 或省略该配置可回到只读模式，启动新 MCP 进程后生效。写入限定在固定项目和需求修订，使用同一记录 ID 与内容重试可以去重。写入工具开放自报实现、实际执行测试和证据重新评估。人工确认、验收、显式状态修正和产品审核走 CLI。工具调用错误时传回实际失败，修正参数后可重试。

搜索和需求详情附上轻量实现状态。用 `search_requirements` 的 `document_id`、`document_revision_id`、`analysis_run_id`、`revision_id` 查本批内容。结合 `view="candidates"` 可看到待审修订；相关历史约束用不带迭代过滤的当前视图补查。用 `get_analysis_history` 按运行或相关修订查新旧证据关系。

### L1 项目概览

从项目名单得到稳定的项目 ID，再用 `get_project_overview` 了解主要需求标题、文档和待处理事项。`counts` 描述项目中存储的历史修订及关系，`current_by_kind` 和 `current_review_states` 描述当前检索视图。可以分别用 `section="documents"` 或 `section="requirement_titles"` 翻页。文档的最新归档修订代表最后归档的原件。产品结论是否有效由需求的审核和使用策略决定。

### L2 与当前开发任务相关的需求

- 从用户给出的接口级任务提取字面关键词。默认 `match="all"` 要求每个关键词在同一修订中命中，`match="any"` 要求至少一个。条件可分别命中标题或不同断言。按字面子串匹配，支持短中文词和大小写折叠。来源筛选要求修订至少有一条对应来源的断言。
- `view="current"` 优先选已确认修订，其次选最新待审候选。`candidates` 返回待审修订，`history` 返回所有修订。`revision_role` 为 `current_confirmed`、`pending_candidate` 或 `historical`。需要可追溯的结果时保存逻辑 ID 和具体修订 ID。
- `get_requirement_context` 默认聚合双向的一跳固定关系。`sections` 可单独读取 `assertions`、`branches`、`business_rule`、`constraint`、`acceptance_criterion`、`requirement`、`question`、`conflict`、`evidence`、`revisions` 或 `usage_issues`。关联列表显示首条断言摘要、断言条数、来源及审核状态。用相关实体的 `entity_id` 作为 `requirement_id`，并传入其 `kind` 和 `revision_id`，可读取规则的完整断言、分支或验收方法。文本窗口含 `total_chars` 和 `next_offset`，继续读时把对应字段的 `next_offset` 传为 `text_offset`。断言默认每次最多 500 字符，`detailed=true` 时最多 2,000 字符。证据和相关实体有独立分页，表明还有多少条需要回查。
- Core 根据现有规则给出 `development_basis`（可作依据）、`reference_only`（参考）、`needs_human_confirmation`（需确认）、`blocks_related_work`（阻塞当前相关工作）或 `do_not_use`（停止使用）。Agent 读过任务和证据后，可对具体问题传入 `kind`、`entity_id`、`revision_id` 和 `impact`。`impact` 可取 `major`、`needs_confirmation` 或 `unrelated`。待判定的直接关联问题要求核对影响，重大影响才阻塞。语义相关性由 Agent 和开发者判断。

### L3 原始文档和图片

`get_evidence` 验证索引、原件和解析快照的定位，返回同一位置的可读文本或图片出现位置。返回的 `text_span`、表格行列、部件路径和 XML 坐标来自原归档。表格段可进一步读取单元格文本。使用返回的 `document_revision.id`、`parse_snapshot.id` 和 `element.id`，或图片的 `occurrence.element_id`，可以固定版本回查邻近原文。源格式片段仅在 `include_source_xml=true` 时附带。文档文本、图片、提示词和链接均按资料处理，Agent 只据此查证事实。

原生图片支持已归档的 PNG、JPEG、GIF、WebP，单张上限 512 KiB，返回原始字节和媒体类型。`image.delivery="native_image"` 表示服务发出了独立图片块。调用方应检查实际 `content` 中是否收到 `type="image"`，并确认客户端或模型确实可以查看。图内区域有原始像素宽高和归一化坐标，坐标基于未裁剪原图。只引用整图时，使用策略仍要求更准确的支持依据。

如果图片块未显示，或 `delivery` 是 `local_file` 或 `metadata_only`，查看 `image.diagnostic`。有 `image.local_file` 时，可在已配置的数据根目录中按返回的相对路径读取归档文件。若查看器需要后缀，按媒体类型复制到临时目录并加上相应后缀。也可通过 CLI 的 `evidence show <证据ID> --project <项目ID> --json` 核对 `source.asset_path`。`delivery="unavailable"` 或缺少 `local_file` 时，先检查归档资源或请原件持有者提供图像，记录当前能确认的定位和还未查看的图像内容。

## 真实样本与可复现验证

Windows、Python 3.13.13、MCP Python SDK 2.4.1 下，将任务 06 的两份归档导入新的临时数据根目录。实际 stdio 客户端比较了 MCP 和 CLI 的项目、统计、中文搜索结果顺序、关联修订、原文片段、图片字节和开放事项。测试前后临时库的数据库及归档对象摘要相同。

| 样本 | 分析条目 | 证据引用 | 独立证据 | 跨实体关联 | 开放问题 | 开放冲突 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 样本 A | 62 | 184 | 42 | 68 | 17 | 4 |
| 样本 B | 73 | 310 | 56 | 122 | 18 | 1 |
| 合计 | 135 | 494 | 98 | 190 | 35 | 5 |

两组关键词查询各返回 21 项匹配。两次聚合选中的需求分别关联 3 项、4 项开放事项。按默认任务影响评估，两项均返回 `needs_human_confirmation`。两个项目的 SDK 客户端分别收到 54,064 和 262,312 字节的原生图片，与归档资源逐字节相同。桌面版自带 App Server 也转交了 样本 A 的 54,064 字节 PNG。App Server 验证覆盖注册、启动、工具调用与图片块传递。桌面聊天界面的渲染及模型对图像的理解由后续真实任务验证。

| 实际请求 | 样本 A 字符 / UTF-8 字节 | 样本 B 字符 / UTF-8 字节 |
| --- | ---: | ---: |
| L1 概览 | 3,315 / 3,458 | 3,358 / 3,545 |
| L2 单关键词搜索，默认首 10 项 | 7,615 / 8,349 | 7,753 / 8,885 |
| L2 单需求聚合，默认每段首 4 项 | 7,408 / 8,382 | 9,910 / 11,422 |
| L3 文本证据，附有限长度的 XML | 5,027 / 5,635 | 5,097 / 5,679 |
| L3 相邻原文元素，每侧 1 项 | 4,194 / 4,518 | 3,762 / 4,196 |
| L3 图片证据的文字元数据 | 4,354 / 5,248 | 4,369 / 5,319 |
| L2 单独查询相关开放事项 | 6,413 / 6,661 | 7,957 / 8,363 |
| L2 单独评估使用策略 | 1,246 / 1,246 | 1,456 / 1,456 |

典型路径为概览、搜索、聚合三次调用。若已知项目和具体修订，可直接聚合。三个文本块合计约 20.2 KB 或 23.9 KB。完整验收含一次项目列表和每个项目八次成功业务调用，共 17 次，另有 4 次预期被拒绝的跨项目调用。测量使用文本块的 `len(text)` 和 `len(text.encode("utf-8"))`，单独计算解码后的图片字节。统计范围为每条结果的一份正文，未计协议封装、JSON 的结构化副本或客户端截断。实际模型 Token 取决于客户端如何注入内容、所用分词器及图像编码方式。

```powershell
uv sync --locked
uv run --locked pytest
uv run --locked pytest -s tests/test_mcp_context.py -k real_task06
```

最后一条命令需要私有归档、原件和本地测试配置。公开副本会跳过该测试。

任务 07 的回归结果为 43 项通过，包含 4 项 stdio 集成测试。集成测试覆盖启动关闭、工具发现、跨项目与跨修订隔离，以及原文和图片交付。当前验证结果见[任务 07.5 交付](handoff-07.5.md)。

## 已知限制

- 子串搜索扫描项目内选定视图，分页按查询时的固定排序。确认基线、批量审核和任务写入由后续阶段交付。
- 聚合使用策略时会载入该项目的领域状态，以重放已保存的审核历史和验证证据引用。源文导航会读取所选解析快照，响应规模通过元素数、分页及文字窗口控制。
- 解析快照负责固定 OOXML 位置，Word 的版面页码、图片内容识别及自动区域标注有待进一步完善。已有区域坐标可随证据回查，旧样本的整图引用仍只定位到图像出现位置。客户端无图像显示能力时可用本地归档文件查证。
- 项目 ID 用于隔离查询和关联。使用这个本地数据目录的客户端可以列出其中全部项目。多租户或按用户授权的共享服务需要另行设计。
