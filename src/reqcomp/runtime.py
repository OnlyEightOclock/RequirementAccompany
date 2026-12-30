# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
"""Compose the CLI and MCP data services from their shared runtime settings."""

from reqcomp.adapters.parsing.domain import read_source_xml
from reqcomp.adapters.storage.sqlite import SQLiteStore
from reqcomp.core.management import Management
from reqcomp.settings import get_data_dir


def management() -> Management:
    return Management(SQLiteStore(get_data_dir()), read_source_xml)
