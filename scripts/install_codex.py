# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Register the local ReqComp MCP and install its user-scoped Codex skill."""

import json
import os
from pathlib import Path
import shutil
import tempfile
import tomllib
from uuid import uuid4

from reqcomp.settings import get_data_dir


def main() -> None:
    source = Path(__file__).resolve().parents[1]
    command = shutil.which("uv")
    if command is None:
        raise SystemExit("uv was not found on PATH")

    codex_home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex").expanduser().resolve()
    config = codex_home / "config.toml"
    skill_source = source / "skills" / "reqcomp-ingest"
    skill_root = Path.home() / ".agents" / "skills"
    skill_target = skill_root / skill_source.name
    if not (skill_source / "SKILL.md").is_file():
        raise SystemExit(f"Skill source missing: {skill_source}")
    if skill_target.is_symlink() or (codex_home / "skills" / skill_source.name).exists():
        raise SystemExit("An existing reqcomp-ingest skill must be reviewed before installation")
    if skill_target.exists():
        files = {file.relative_to(skill_source): file.read_bytes()
                 for file in skill_source.rglob("*") if file.is_file()}
        installed = {file.relative_to(skill_target): file.read_bytes()
                     for file in skill_target.rglob("*") if file.is_file() and not file.is_symlink()}
        if files != installed:
            raise SystemExit(f"Existing skill differs. Move it aside before updating: {skill_target}")

    original = config.read_bytes() if config.exists() else None
    parsed = tomllib.loads(original.decode("utf-8")) if original is not None else {}
    launch = {
        "command": Path(command).resolve().as_posix(),
        "args": ["--directory", source.as_posix(), "run", "--locked", "reqcomp-mcp"],
        "startup_timeout_sec": 30,
        "env": {"REQCOMP_DATA_DIR": get_data_dir().as_posix(), "REQCOMP_MCP_WRITE": "1"},
    }
    servers = parsed.get("mcp_servers", {})
    if "reqcomp" in servers and servers["reqcomp"] != launch:
        raise SystemExit(f"Existing reqcomp MCP configuration differs. Review this entry first: {config}")

    backup = None
    if "reqcomp" not in servers:
        def literal(value) -> str:
            return json.dumps(value, ensure_ascii=False)

        addition = (
            f'\n\n[mcp_servers.reqcomp]\ncommand = {literal(launch["command"])}\n'
            f'args = {literal(launch["args"])}\nstartup_timeout_sec = 30\n'
            '\n[mcp_servers.reqcomp.env]\n'
            + "".join(f"{key} = {literal(value)}\n" for key, value in launch["env"].items())
        ).encode("utf-8")
        updated = (original or b"") + addition
        expected = dict(parsed, mcp_servers={**servers, "reqcomp": launch})
        if tomllib.loads(updated.decode("utf-8")) != expected:
            raise SystemExit("Proposed configuration changes more than the ReqComp entry")
        codex_home.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=codex_home, prefix=".reqcomp-config-", delete=False) as handle:
            staged = Path(handle.name)
            handle.write(updated)
        try:
            if (config.read_bytes() if config.exists() else None) != original:
                raise SystemExit("Codex configuration changed during installation. Retry after reviewing it")
            if original is not None:
                backup = codex_home / f"config.toml.before-reqcomp-{uuid4().hex}.bak"
                with backup.open("xb") as handle:
                    handle.write(original)
            staged.replace(config)
        finally:
            staged.unlink(missing_ok=True)

    if not skill_target.exists():
        skill_root.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(prefix=".reqcomp-skill-", dir=skill_root) as staging:
            staged = Path(staging) / skill_target.name
            shutil.copytree(skill_source, staged)
            staged.rename(skill_target)
    print(json.dumps({
        "config": str(config), "config_backup": str(backup) if backup else None,
        "skill": str(skill_target / "SKILL.md"), "launch": launch,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
