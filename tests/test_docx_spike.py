# SPDX-License-Identifier: LicenseRef-MITNC-1.1
# Rights-Reserved: TDM reserved under EU 2019/790 Art. 4(3), subject to LICENSE
from reqcomp.adapters.parsing.docx_spike.__main__ import discover_samples, main


def test_discover_samples_recursively_and_case_insensitively(tmp_path):
    nested = tmp_path / "子目录"
    nested.mkdir()
    first = tmp_path / "a.docx"
    second = nested / "b.DOCX"
    for path in (first, second, nested / "notes.txt"):
        path.touch()

    assert discover_samples(tmp_path) == [first, second]


def test_missing_or_empty_fixtures_stop_before_writing(tmp_path, capsys):
    samples = tmp_path / "samples"
    out = tmp_path / "output"
    args = ["--samples", str(samples), "--out", str(out)]

    assert main(args) == 2
    assert "缺少 DOCX 测试样本目录" in capsys.readouterr().err
    samples.mkdir()
    assert main(args) == 2
    assert "没有 DOCX 文件" in capsys.readouterr().err
    assert not out.exists()
