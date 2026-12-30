# ReqComp 任务 07.5 交付与交接

ReqComp 已注册到本机 Codex 用户级配置，`reqcomp-ingest` 已安装。下一份真实需求到来时，从[日常使用手册](quickstart.md)开始，先导入 DOCX，再在业务仓库首次绑定长期项目 ID。用户仍用自己的方式指定接口和开发范围。

## 日常工作闭环

| 环节 | 交付 |
| --- | --- |
| 长期项目 | `project resolve` 接受确切项目 ID 或唯一项目名称。创建时可选好记的 ID 作长期别名，有重名时列出可供选择的 ID。原件文档、文档修订、需求实体及需求修订、分析运行、实现记录和测试证据各有自己的身份。 |
| 正式导入 | `document import` 归档原件与解析快照，`analysis source` 返回已核验的定位和可读资源。Skill 编排事实提取、原文复核、现有项目历史交叉检查和分析摘要。 `analysis schema`、`analysis validate`、`analysis import` 组成正式领域数据的校验入库链路。 |
| 增量变更 | 新功能使用独立文档，原件修订用 `--document` 指定原 Document ID，独立变更单经分析关联历史修订。修改使用同一逻辑需求 ID 追加候选。重复、补证、冲突、废弃建议和不确定关系保存具体依据。 `analysis history` 和 `get_analysis_history` 可回查。有效历史需求继续参与检索，确认新版仍由人工审核。 |
| 开发接入 | 首次把[接入模板](../templates/agents-reqcomp.md)合入对应业务项目现有的 `AGENTS.md`。开发前用需求工具核对范围、规则、约束、验收和历史问题，完成后登记实际实现与测试。成熟项目可以从下一份需求逐步收录。 |
| 实现状态 | 按需求修订显示未知、尚未实现、部分实现、已实现、已验证。实现断言和验收覆盖、实际测试及剩余项参与推导。原版事件继续可查，新版独立评估。CLI 支持人工修正并保留原因。 |
| 追溯 | 实现记录保存本次任务、实际完成内容、固定需求与验收修订、覆盖断言、相对代码路径和符号、来源及可选任务、仓库和提交标识。测试证据记录类型、实际命令、结果、相对路径、具体修订、执行时间和可选提交及日志引用。重新评估可标记失效证据，保留原记录。 |

## 入口和权限

- CLI 的 `requirement search` 可按文档、文档修订、分析运行或需求修订缩小范围。 `implementation list` 和 `implementation show --history` 查进度及历史，`implementation record`、`implementation test`、`implementation update` 登记实现、测试与状态事件。各输入可用 `implementation schema` 查看。
- MCP 新增查询 `get_analysis_history`、`get_implementation_status` 和 `list_implementation_statuses`。需求搜索和详情附实现状态。按迭代查候选后，在全项目当前视图核对仍有效的旧规则。
- 正式 MCP 已启用 `record_implementation`、`record_test_evidence`、`update_implementation_status`。写入绑定项目、具体需求修订和记录 ID，事务内校验并去重。Agent 可登记自报实现、实际测试、验证缺口和重新评估。人工验收、显式状态修正和产品审核使用人工 CLI 入口。服务的工具清单限定在需求查询和开发追溯范围。设 `REQCOMP_MCP_WRITE=0` 后重启 MCP 进程即可只读。

[数据模型](data-model.md) · [CLI、数据与 Schema](storage.md) · [MCP 工具](mcp.md)

## 本机安装

参见[安装、配置备份和回滚](quickstart.md)。请在本机记录配置备份的位置。

## 验证范围

- Windows 11、Python 3.13.13、SQLite 3.50.4，使用 `uv sync --locked` 和 `uv run --locked pytest`。全量 **56 项测试通过**。测试保留原有样本回归，用临时库覆盖新文档、原文档修订、历史修改、重复补证、项目隔离、真实定位和追溯权限。
- 从有旧原件、证据、审核和需求的合成 v1 库验证迁移、迁移前备份、故障回滚恢复和中文路径搬迁。正式数据目录直接初始化 v2。
- 用实际 MCP stdio 会话验证只读与写入工具、同一记录重试、跨项目或修订限制、错误回包和 CLI 一致性。写入使用临时库。
- 使用桌面版自带的 `codex-cli 0.180.0-alpha.5.1`，在另一处带中文和空格的临时业务目录启动 App Server，读取本机正式配置。发现 15 个 MCP 工具和用户级启用的 Skill，成功调用 `health` 和 `list_projects`。已有桌面会话的控制套接字未能连接，当前已打开的会话是否刷新需要在新会话确认。
- Skill 格式已校验，归档、正式分析校验与持久化用合成 DOCX 走通。下一份真实文档用于验证模型实际读图、业务判断与真实接口协作效果。遇到复杂 Word 版式、不可读嵌入对象和缺少定位信息的图片区域时，Skill 会记录诊断并保留可定位的证据。

## 回滚与下一步

1. 按[备份与恢复步骤](quickstart.md#7-备份恢复迁移与卸载)备份完整数据。旧库迁移失败时，用 `db status` 核对原库，找到 `backups/pre-migration-v1-…` 中的完整副本，恢复到新目录再核查。
2. 用 `codex mcp remove reqcomp` 撤回服务。如果确认安装后配置无其他变化，可用上述备份恢复 `config.toml`。将 `reqcomp-ingest` 的安装目录移出发现范围即可停用 Skill。需求数据保留在正式数据目录。 [更新、卸载和重装命令](quickstart.md#7-备份恢复迁移与卸载)
3. 收到下一份真实需求后，打开新 Codex 会话，确认工具与 Skill 可见并调用 `health`。仍未刷新时重启 Desktop。导入 DOCX，首次接入时合并模板，再提供一条真实接口级开发指令。核对历史规则、开放问题、代码结果、测试及对应记录 ID。任务 08 等待这次真实开发。
