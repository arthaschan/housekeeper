"""补录脚本的目录层级保真：子目录必须保留完整层级，不能只取第一层。

回归背景：部分产品的「附加契約」下还有二层子目录（如 `附加契約/「樂無憂」住院惠益附加契約/xx.pdf`）。
早期 collect() 只用 `rel.parts[0]` 作为子目录，导致 3 层目录：
1) 标题丢掉真实归属（多子目录混成一层，同名文件互相覆盖）；
2) `pdf_rel` 与磁盘真实路径不符，批量上传时报「本地缺失 1322」。
"""
from __future__ import annotations

from pathlib import Path

from scripts.supplement_folder import collect, safe_title


def test_collect_keeps_full_subdir_hierarchy(tmp_path: Path) -> None:
    (tmp_path / "保單契約").mkdir()
    (tmp_path / "保單契約" / "a.pdf").write_bytes(b"x")
    (tmp_path / "附加契約" / "「樂無憂」附加契約").mkdir(parents=True)
    (tmp_path / "附加契約" / "「樂無憂」附加契約" / "b.pdf").write_bytes(b"x")
    (tmp_path / "附加契約" / "自願醫保尊耀計劃").mkdir(parents=True)
    (tmp_path / "附加契約" / "自願醫保尊耀計劃" / "c.pdf").write_bytes(b"x")
    # 产品根目录下的散文件不入库（没有目录归属）
    (tmp_path / "root.pdf").write_bytes(b"x")

    got = {p.name: sub for p, sub, _ in collect(tmp_path)}
    assert got == {
        "a.pdf": "保單契約",
        "b.pdf": "附加契約/「樂無憂」附加契約",
        "c.pdf": "附加契約/自願醫保尊耀計劃",
    }


def test_safe_title_limits_utf8_bytes() -> None:
    long_title = "[AIA_健康系列] 产品__附加契約__" + "很长的文件名" * 40
    out = safe_title(long_title)
    assert len((out + ".md").encode("utf-8")) <= 255
    assert out != long_title
    # 未超限时原样返回
    assert safe_title("短标题") == "短标题"
