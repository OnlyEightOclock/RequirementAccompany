# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
import asyncio
import json
import shutil

from mcp import Client, StdioServerParameters
from typer.testing import CliRunner

from reqcomp.cli import app
from reqcomp.core.health import check_health


def test_core_health_uses_default_data_dir(monkeypatch):
    monkeypatch.delenv("REQCOMP_DATA_DIR", raising=False)

    report = check_health()

    assert report.status == "ok"
    assert report.data_dir.is_absolute()
    assert report.data_dir.name == "ReqComp"
    assert report.reqcomp_version
    assert report.python_version
    assert report.sqlite_version


def test_cli_health_uses_core_and_configured_data_dir(monkeypatch, tmp_path):
    data_dir = tmp_path / "需求 资料"
    monkeypatch.setenv("REQCOMP_DATA_DIR", str(data_dir))

    result = CliRunner().invoke(app, ["health"])

    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report == check_health().model_dump(mode="json")
    assert report["data_dir"] == str(data_dir.resolve())
    assert not data_dir.exists()


def test_mcp_health_over_stdio(monkeypatch, tmp_path):
    data_dir = tmp_path / "需求 资料"
    monkeypatch.setenv("REQCOMP_DATA_DIR", str(data_dir))
    command = shutil.which("reqcomp-mcp")
    assert command is not None, "Run tests from the installed project with uv run pytest."
    params = StdioServerParameters(
        command=command, env={"REQCOMP_DATA_DIR": str(data_dir)}
    )

    async def call_health():
        async with asyncio.timeout(20):
            async with Client(params) as client:
                listing = await client.list_tools()
                assert any(tool.name == "health" for tool in listing.tools)
                return await client.call_tool("health", {})

    result = asyncio.run(call_health())

    assert not result.is_error
    assert result.structured_content == check_health().model_dump(mode="json")
    assert result.structured_content["data_dir"] == str(data_dir.resolve())
    assert not data_dir.exists()
