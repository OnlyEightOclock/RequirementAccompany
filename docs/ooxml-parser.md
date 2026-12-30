# 正式 OOXML DOCX 解析器

解析器读取一份只读的 DOCX 字节快照，用 OOXML 中的部件、关系和元素位置承载证据。正文按照 XML 原始顺序输出。页眉和页脚保留各自的原始顺序，并通过分节关系说明适用范围。位置绑定文件修订，可以回查包含原文的 XML 节点。[WordprocessingML 的文档部件](https://learn.microsoft.com/en-us/office/open-xml/word/structure-of-a-wordprocessingml-document)

## 运行与产物

安装基础依赖后，将获准使用的 DOCX 放到下方示例路径，或按实际文件名修改命令。

```powershell
uv sync --locked
$docxSample = "tests/fixtures/docx/example.docx"
uv run --locked python -m reqcomp.adapters.parsing $docxSample --out data/ooxml-parser/local-run
```

输出目录应为新建或空目录。导出先写临时目录，成功后发布完整产物。解析失败时写入诊断并返回非零状态，重跑可以指定新的目录。

| 产物 | 内容 |
| --- | --- |
| `document.json` | 逻辑文档、修订、元素结构、资源、资源出现位置及诊断。原件 SHA-256 位于 `revision.sha256`。 |
| `assets/` | 原始图片及已识别的包内资源。文件按内容摘要保存，可与原包部件逐字节核对。 |
| `preview.html` | 可离线阅读的结构预览，显示标题、编号、表格合并、图片、锚点和诊断。 |
| `diagnostics.json` | 可供程序读取的诊断，含错误代码、严重级别、消息及可用原件位置。 |

## 接口与模块

```python
from pathlib import Path

from reqcomp.adapters.parsing.models import DocumentParser
from reqcomp.adapters.parsing.ooxml import OoxmlDocxParser

parser: DocumentParser = OoxmlDocxParser()
result = parser.parse(Path("requirements.docx"))
```

接口返回 Pydantic 结构及以资源 ID 索引的原始字节。未来更换解析器时可提供同一接口。再次解析同一逻辑文档的新版本时，通过 `document_id=result.structure.document.id` 或命令行的 `--document-id` 传入已有 ID。定位回查由 `OoxmlDocxParser.read_source_xml(source, location, revision)` 提供，会核对原件摘要、修订和节点类型，再返回该节点的 XML 序列化。

| 模块 | 职责 |
| --- | --- |
| `models.py` | 定义 `DocumentParser`、Pydantic 文档结构、资源字节及解析异常的接口。 |
| `ooxml.py` | 控制只读快照、修订身份、公开模型转换和原文回查。 |
| `_ooxml.py`、`_capture.py` | 读取 ZIP 部件、Word 关系和有序元素，保留结构、资源与诊断。 |
| `_word_text.py` | 解析标题、段落和字符格式、列表定义及计数。 |
| `export.py`、`__main__.py` | 写入本地结构 JSON、离线预览、资源和诊断，提供独立运行入口。 |

## 最终模型

| 模型 | 身份和主要字段 |
| --- | --- |
| Document | `id` 表示跨版本的逻辑文档。首版可由文件摘要生成初始 ID，后续版本沿用调用方提供的 ID。 |
| DocumentRevision | `id` 由逻辑文档和原件摘要派生，另含 `document_id`、文件名、字节数和 SHA-256。 |
| DocumentElement | 稳定 `id`、顺序、父元素、类型、位置、文字、标题级别、段落格式、带位置和区间的文字片段、列表信息及结构细节。表格单元格保留跨度和合并起点。 |
| Asset | 以原始字节 SHA-256 标识，含包内部件、媒体类型、大小和导出相对路径。 |
| AssetOccurrence | 某处资源使用实例，含元素 ID、位置、资源 ID、关系 ID、锚点类型、所在段落、相邻元素和当前段落中的文字偏移。另保留原始关系及备用资源，例如同一绘图的 SVG 与位图。 |
| SourceLocation | 包含修订 ID、包内部件、从根节点开始的零基元素索引路径、原始标签和可用的 Word 原生 ID。 |
| ParseDiagnostic | 包含错误代码、严重级别、说明和可用的原件位置或部件名。 |

元素 ID 优先使用在部件中唯一的 Word 原生标识。没有可用标识时使用内容或结构指纹，在相同指纹重复出现时加上组内次序。插入其他内容导致 XML 路径变化时，未变元素可沿用原 ID。完全相同的重复节点在重排或插入同内容时仍可能产生歧义。跨修订引用某个元素时使用 `revision.id + element.id`。图片资源 ID 由字节确定，图片出现 ID 由绘图元素身份派生。

## 相对实验版的变化

- 正式输出有版本化接口和结构模型。实验中的 XML 路径用于定位，正式的身份另用逻辑文档和原生 ID 或内容指纹生成。
- 保留格式片段、原始文字和列表标记。常见十进制、字母、罗马数字和项目符号可生成列表标签，支持多级模板、起始值覆写和常见重启规则。原文段落文字与计算出来的列表标记分别保存。[编号模板](https://learn.microsoft.com/en-us/dotnet/api/documentformat.openxml.wordprocessing.leveltext)、[运行级文字属性](https://learn.microsoft.com/en-us/dotnet/api/documentformat.openxml.wordprocessing.runproperties)
- 图片资源与出现位置分离。实验中已确认样本 B 的 16 次图片出现共用 15 份独立资源，正式模型直接表达这层关系。
- 保留实验命令和候选输出。两个入口共用 OOXML 采集逻辑，正式解析无需安装实验依赖。

## 当前边界

- OMML 公式、复杂文本框和浮动对象保留具体原件位置、可读取的内容及诊断。公式排版、浮动对象在页面上的精确坐标、环绕效果和复杂文本框的视觉还原留待后续。
- 页码与分页通过具体 Word 渲染才能确认。页眉页脚的分节关系、可能的分页标记属于原件结构信息。
- 主题字体和颜色的完整解析、表格条件样式、字体字形及图片项目符号的视觉效果尚未实现。特殊或地域编号格式可保留定义和诊断。
- 备选标记保留选用分支及其他分支的位置。修订、批注、脚注和尾注保留已识别的节点或关系，完整的 Word 显示语义及补充正文投影留待后续。图表和嵌入对象的应用语义也留待后续。未知元素保留诊断，外部资源仅记录关系。
