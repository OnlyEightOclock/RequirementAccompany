# ReqComp · Requirement Companion

[![License: MITNC-1.1](https://img.shields.io/badge/License-MITNC--1.1-red.svg)](https://github.com/the-shop/mitnc/blob/v1.1/LICENSE)

ReqComp 为个人开发工作流保存产品需求、原始证据和实现记录。开发者提出接口级任务，ReqComp 为 AI Agent 提供相关需求依据，帮助检查遗漏和冲突，并追踪需求如何落实到代码与测试。

用 `$reqcomp-ingest` 把 DOCX 导入同一个长期项目。业务仓库首次接入时绑定 Project ID，以后可直接发接口级开发提示词。Agent 能按项目检索原文和历史规则，并把实际实现和测试登记到具体需求修订。[日常使用手册](docs/quickstart.md) · [领域模型](docs/data-model.md)

## 在 Windows 上安装或恢复

1. 安装 uv。已有 uv 时可跳过。装好后重新打开 PowerShell。[uv 安装文档](https://docs.astral.sh/uv/getting-started/installation/#winget)

   ```powershell
   winget install --id=astral-sh.uv -e
   ```

2. 将项目源码连同 `pyproject.toml`、`uv.lock`、`.python-version` 一起复制到新电脑，进入项目根目录。uv 会根据锁文件在本机重建 `.venv`。

   ```powershell
   uv python install 3.13
   uv sync --locked
   uv run --locked reqcomp health
   uv run --locked pytest
   ```

   默认使用 Python 3.13，以支持 Windows 中文路径下的开发安装。需使用 Python 3.11 时，可在新建环境中执行 `uv sync --locked --python 3.11 --no-editable`，再用 `uv run --locked --python 3.11 --no-editable` 运行后续命令。[Python 路径配置文件说明](https://docs.python.org/3.13/library/site.html)

3. 有 ReqComp 备份时，将环境变量指向尚不存在的目录，再运行恢复命令。将示例中的备份路径换成本机路径。所设变量只对当前 PowerShell 和从中启动的进程生效。

   ```powershell
   $env:REQCOMP_DATA_DIR = Join-Path $env:LOCALAPPDATA 'ReqComp-Restored'
   uv run --locked reqcomp backup restore "D:/backups/ReqComp"
   uv run --locked reqcomp db status
   ```

默认使用系统的用户数据目录，Windows 通常是 `%LOCALAPPDATA%\ReqComp`，macOS 通常是 `~/Library/Application Support/ReqComp`，Linux 通常是 `~/.local/share/ReqComp`。设置 `REQCOMP_DATA_DIR` 可以覆盖默认值。相对路径以进程工作目录为基准，给 MCP 客户端配置时建议使用绝对路径。

健康检查用内存 SQLite 执行查询，并报告 ReqComp、Python、SQLite 版本和解析后的数据目录。它不会创建数据目录或数据库，也不检查真实数据目录的读写权限。

## 用 CLI 管理数据

在源码目录运行以下命令，先核对数据目录和 Schema。新增需求的归档、双轮分析和历史交叉检查由 Skill 编排。

```powershell
uv run --locked reqcomp health
uv run --locked reqcomp db status
uv run --locked reqcomp project list --json
```

自行创建项目用 `project create`。归档原件用 `document import`，校验及导入分析用 `analysis validate` 和 `analysis import`。开发追溯入口为 `implementation`。查证、审核、迁移和备份恢复见[数据管理手册](docs/storage.md)。

## 本地样本与公开源码

公开源码不含真实需求文档、截图和分析归档。缺少本地样本或 `data/private-tests.json` 时，依赖这些资料的回归测试会跳过。要试用解析器，请按[解析说明](docs/ooxml-parser.md)提供获准使用的 DOCX。

分享源码时请排除 `data/` 和 `tests/fixtures/docx/`。手动压缩整个工作目录会包含 Git 忽略的文件。

## 连接 MCP 客户端

MCP 是 AI 客户端调用工具的协议。在 Windows 安装 Codex 用户级服务和 Skill 时，在源码目录执行 `uv run --locked python scripts/install_codex.py`。ReqComp 在本机通过标准输入输出（stdio）提供查询工具，设置 `REQCOMP_MCP_WRITE=1` 后另外提供三项开发追溯写入工具。通用客户端的启动参数如下，替换为自己的源码绝对路径。

```json
["--directory", "C:/path/to/ReqComp", "run", "--locked", "reqcomp-mcp"]
```

如果客户端找不到 `uv`，使用 `uv.exe` 的完整路径。如果数据目录采用自定义位置，在客户端的服务配置中将 `REQCOMP_DATA_DIR` 设为和 CLI 一致的绝对路径。启动后调用 `health` 核对路径，再调用 `list_projects` 核对能读取的项目。[Codex 安装、备份和卸载](docs/quickstart.md) · [MCP 使用手册](docs/mcp.md) · [业务项目 AGENTS.md 模板](templates/agents-reqcomp.md)

## 项目文档

- [任务 07.5 交付与下一阶段](docs/handoff-07.5.md)
- [历史阶段交接（2026-12-28）](docs/handoff-2026-12-28.md)
- [总体架构与目录结构](docs/architecture.md)
- [核心数据模型](docs/data-model.md)
- [SQLite 持久化、CLI 和验证结果](docs/storage.md)
- [MCP 使用手册、Codex 接入和真实样本验证](docs/mcp.md)
- [技术选型与 DOCX 解析比较](docs/technology.md)
- [分阶段开发路线图](docs/roadmap.md)
- [DOCX 解析实验与复现方法](docs/docx-spike.md)
- [正式 OOXML 解析器与数据模型](docs/ooxml-parser.md)
- [需求理解实验与提取架构建议](docs/requirement-understanding.md)
- [项目开发约定](AGENTS.md)

## 许可证

Copyright (c) 2026 OnlyEightOclock

本项目采用 [MIT + No Capture License（MITNC-1.1）](LICENSE)。第 2 条规定了授权排除条件及文本与数据挖掘权利保留。使用和分发时请遵守完整许可条款。
