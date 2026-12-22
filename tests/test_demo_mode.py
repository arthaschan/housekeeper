"""演示系统（DEMO_MODE）：知识库只有内置演示问答，首页给出示例问题。"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

from app.demo_seed import DEMO_QA

ROOT = Path(__file__).resolve().parent.parent


def test_demo_qa_bank_has_5_to_10_well_formed_pairs():
    assert 5 <= len(DEMO_QA) <= 10
    assert len({q["question"] for q in DEMO_QA}) == len(DEMO_QA)
    assert len({q["label"] for q in DEMO_QA}) == len(DEMO_QA)
    for q in DEMO_QA:
        assert q["question"].strip().endswith("？") or q["question"].strip().endswith("?")
        assert len(q["answer"].strip()) >= 80, q["question"]
        assert "演示" in q["tags"]


def test_demo_seeding_loads_only_demo_kb(tmp_path):
    """演示模式下全新库只应出现演示问答文档，不能混入正式知识库的任何内容。"""
    env = {
        **os.environ,
        "DATA_DIR": str(tmp_path / "data"),
        "CORPUS_DIR": str(tmp_path / "corpus"),
        "SOURCE_ROOT": str(tmp_path / "no_such_source"),
        "APP_SECRET": "demo-test-secret",
        "DEMO_MODE": "1",
        "LOCAL_ONLY": "1",
        "NO_SCHEDULER": "1",
        "DISABLE_FTS": "1",
    }
    code = (
        "import json\n"
        "from app.db import init_db\n"
        "init_db()\n"
        "from app.seed import seed_all\n"
        "seed_all()\n"
        "from app.db import q\n"
        "docs = [dict(r) for r in q('SELECT title, tags FROM document')]\n"
        "print('RESULT=' + json.dumps({'titles': [d['title'] for d in docs]}, ensure_ascii=False))\n"
    )
    out = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env,
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-800:]
    line = [ln for ln in out.stdout.splitlines() if ln.startswith("RESULT=")][-1]
    titles = json.loads(line.split("=", 1)[1])["titles"]
    assert len(titles) == len(DEMO_QA)
    assert set(titles) == {q["question"] for q in DEMO_QA}


def test_meta_exposes_demo_questions_only_in_demo_mode(client, monkeypatch):
    from app import config

    monkeypatch.setattr(config, "DEMO_MODE", False)
    m = client.get("/api/meta").json()
    assert m["demo"] is False and m["demo_questions"] == []

    monkeypatch.setattr(config, "DEMO_MODE", True)
    m = client.get("/api/meta").json()
    assert m["demo"] is True
    assert len(m["demo_questions"]) == len(DEMO_QA)
    assert m["demo_questions"][0]["question"] == DEMO_QA[0]["question"]
    assert "answer" not in m["demo_questions"][0]
