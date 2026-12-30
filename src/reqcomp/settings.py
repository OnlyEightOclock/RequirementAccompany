# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Resolve runtime configuration without creating user files."""

import os
from pathlib import Path

from platformdirs import user_data_path


def get_data_dir() -> Path:
    """Return the configured data root or the platform's per-user default."""
    override = os.environ.get("REQCOMP_DATA_DIR")
    if override:
        return Path(override).expanduser().resolve()
    return user_data_path("ReqComp", appauthor=False).resolve()


def mcp_writes_enabled() -> bool:
    """Enable MCP development tracking only when explicitly requested at startup."""
    return os.environ.get("REQCOMP_MCP_WRITE", "").strip() == "1"
