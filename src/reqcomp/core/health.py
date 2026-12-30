# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Shared runtime diagnostic for ReqComp entry points."""

import sqlite3
from contextlib import closing
from importlib.metadata import version
from pathlib import Path
from platform import python_version
from typing import Literal

from pydantic import BaseModel

from reqcomp.settings import get_data_dir


class HealthReport(BaseModel):
    status: Literal["ok"] = "ok"
    reqcomp_version: str
    python_version: str
    sqlite_version: str
    data_dir: Path


def check_health() -> HealthReport:
    """Check that SQLite works in memory and resolve the configured data root."""
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.execute("SELECT 1").fetchone()

    return HealthReport(
        reqcomp_version=version("reqcomp"),
        python_version=python_version(),
        sqlite_version=sqlite3.sqlite_version,
        data_dir=get_data_dir(),
    )
