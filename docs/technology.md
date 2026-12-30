# 技术选型

## 基础技术

| 选型 | 采用理由 |
| --- | --- |
| Python 3.11+ | 以 3.11 为最低版本，保留跨平台支持。开发环境默认使用 3.13，便于 Windows 在中文路径下进行可编辑安装。Python 自 3.13 起优先按 UTF-8 读取此类安装生成的路径文件。[Python site 文档](https://docs.python.org/3.13/library/site.html) |
| uv 与 uv_build | 由 uv 负责解释器、环境、依赖锁定，uv_build 用标准的 `src` 布局打包。新电脑通过 `uv sync --locked` 重建环境。[uv 锁定和同步](https://docs.astral.sh/uv/concepts/projects/sync/) |
| SQLite 与 `sqlite3` | 适合单人本地数据，支持事务、多对多关系和查询，数据库随资料搬迁。先使用 Python 标准库，随实际存储用例建立迁移和查询。[Python sqlite3](https://docs.python.org/3.11/library/sqlite3.html) |
| Pydantic v2 | 用类型和校验定义共用输入输出。当前用于健康报告，后续用于业务模型和入口数据验证。 |
| Typer | 用少量代码提供命令、参数校验和帮助，Core 用例负责业务行为。 |
| 官方 MCP Python SDK v2 | Python 3.11 起可用，提供高层 `MCPServer` 与本地 stdio 传输。用 SDK 的客户端测试实际协议调用，当前只注册健康检查。[SDK 入门](https://py.sdk.modelcontextprotocol.io/get-started/first-steps/)、[PyPI 包信息](https://pypi.org/project/mcp/) |
| platformdirs | 将本地数据默认放在各操作系统惯用的用户目录，仍可用环境变量覆盖。[platformdirs 文档](https://platformdirs.readthedocs.io/en/stable/explanation.html) |
| pytest | 测试目录集中管理。当前覆盖 Core 自检、CLI 适配和 MCP 子进程调用。 |

## DOCX 解析候选

DOCX 是包含正文、样式、媒体和关系文件的 Office Open XML（OOXML）包。解析评估以证据回查为优先目标。摘录能否准确定位到指定版本的原件、段落、表格单元格或图片锚点，决定它能否支撑后续需求追溯。[WordprocessingML 文档结构](https://learn.microsoft.com/en-us/office/open-xml/word/structure-of-a-wordprocessingml-document)

| 方案 | 优点 | 需要验证的地方 |
| --- | --- | --- |
| Docling | 支持 DOCX，有统一的文档表示，保留多格式扩展空间。 | 验证原始节点位置、中文编号、表格合并、图片关联，以及可选择的依赖、运行体积和离线情况。DOCX 是流式文档，页图与页码依赖渲染。[支持格式](https://docling-project.github.io/docling/usage/supported_formats/)、[Docling 文档模型](https://docling-project.github.io/docling/concepts/docling_document/)、[DOCX 分页讨论](https://github.com/docling-project/docling/issues/2074) |
| OOXML 直接解析 | 能控制包内文件和节点的定位方式，读取正文、关系和媒体时可降低高层转换带来的信息损失。 | 需自行处理样式和编号继承、合并单元格、嵌套表格、浮动图片、修订、页眉页脚等，维护成本取决于真实文档复杂度。[Microsoft 结构说明](https://learn.microsoft.com/en-us/office/open-xml/word/structure-of-a-wordprocessingml-document) |
| python-docx | 能先用较小的 Python 适配器读取常见段落和表格，支持按文档顺序遍历顶层段落和表格。 | 表格拓扑、修订内容、浮动图片和精确原始定位需验证或补读 OOXML。官方高层图片支持以行内图片为主。[Document API](https://python-docx.readthedocs.io/en/latest/api/document.html)、[表格](https://python-docx.readthedocs.io/en/latest/user/tables.html)、[图片](https://python-docx.readthedocs.io/en/latest/user/shapes.html) |
| Pandoc | 可用已有的 DOCX 读取器导出 JSON 语法树，可配置修订处理，支持提取媒体。 | 需要单独分发可执行程序，转换结果的 Word 原始位置需要额外映射与验证。适合作为内容抽取的对照。[Pandoc 用户手册](https://pandoc.org/MANUAL.html) |

## 样本验证与决策

1. 选取可用于本地评估的真实需求文档，覆盖中文样式、自动编号、多级列表、合并或嵌套表格、表格图片与正文图片。如果真实流程依赖修订、批注或页眉页脚，也加入样本。
2. 人工标注关键需求片段及其精确出处。对候选方案逐项记录文本完整性、元素顺序、单元格结构、图片与段落对应、定位可复现性及漏读提示。单独记录安装复杂度与解析耗时。
3. 先验证每条关键引文能否回查。如遇无法可靠解析的结构，评估可否通过 OOXML 补读或明确标记部分结果。页码需求须先约定一个固定渲染版本。
4. 用同一组样本比较 Docling、直接 OOXML 与轻量基线。实验依赖在 uv 的独立依赖组中启用，验证方式和建议见 [DOCX 解析实验](docx-spike.md)。
