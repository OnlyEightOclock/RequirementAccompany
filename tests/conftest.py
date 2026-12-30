# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
import json
from pathlib import Path

import pytest


@pytest.fixture
def private_samples():
    path = Path(__file__).resolve().parents[1] / "data/private-tests.json"
    if not path.is_file():
        pytest.skip("private sample configuration is unavailable")
    return json.loads(path.read_bytes())
