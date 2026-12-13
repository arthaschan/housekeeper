"""今日简报：打开就有，不需要谁去点「生成」。

产品承诺是「早上九点上班，打开就是今天的简报」，所以这里守三件事：

1. `/api/intel/today` 一定要给出稿件，而且状态是已发布（读者不该看到「草稿」）；
2. 反复打开不能越点越多（幂等）；
3. 正文里不许出现采集通道、覆盖缺口这类运维话术。
"""
from __future__ import annotations

from app.db import q1, today


def _count_today() -> int:
    return q1("SELECT COUNT(*) AS n FROM intel_brief WHERE brief_date = ?", (today(),))["n"]


def test_today_brief_exists_and_is_visible_to_readers(client, h_shenyan):
    b = client.get("/api/intel/today", headers=h_shenyan).json()["brief"]
    assert b, "今日简报不应为空"
    assert b["status"] == "published", "自动出稿要直接对全员可见，不能停在草稿"
    assert b["brief_date"] == today()


def test_today_brief_is_idempotent(client, h_shenyan):
    """反复刷新页面不能生成第二份。"""
    first = client.get("/api/intel/today", headers=h_shenyan).json()["brief"]["id"]
    n1 = _count_today()
    second = client.get("/api/intel/today", headers=h_shenyan).json()["brief"]["id"]
    assert first == second
    assert _count_today() == n1


def test_advisor_reads_without_creating(client, h_shenyan, h_advisor):
    """顾问不是出稿人：打开页面只是读，不能凭空多出一份。"""
    from app.core.security import load_user
    from app.db import q1 as _q1

    advisor = load_user(_q1("SELECT id FROM employee WHERE account = 'zhouyu'")["id"])
    assert not advisor.can("intel.generate"), "顾问不该有出稿权限"

    client.get("/api/intel/today", headers=h_shenyan)  # 出稿由有权限的人完成
    before = _count_today()
    r = client.get("/api/intel/today", headers=h_advisor)
    assert r.status_code == 200
    assert _count_today() == before


def test_today_brief_reads_like_a_report(client, h_shenyan):
    md = client.get("/api/intel/today", headers=h_shenyan).json()["brief"]["content_md"]
    for ops_word in ("覆盖缺口", "待核实", "采集通道", "生成方式", "本地引擎"):
        assert ops_word not in md, f"简报里不该出现运维话术：{ops_word}"
    assert md.lstrip().startswith("#"), "应当是一份有标题的文档"


def test_scheduler_does_not_create_a_second_copy(client, h_shenyan):
    from app import scheduler

    client.get("/api/intel/today", headers=h_shenyan)
    before = _count_today()
    msg = scheduler.run_once("test")
    assert "就绪" in msg
    assert _count_today() == before


# ---------------------------------------------------------------- 同日重出
def _count_on(day: str) -> int:
    return q1("SELECT COUNT(*) AS n FROM intel_brief WHERE brief_date = ?", (day,))["n"]


def test_regenerate_rewrites_that_row_instead_of_adding_one(client, h_shenyan):
    """同一天重出＝改写同一行。

    回归背景：以前每次都新插一行，同一天就躺着两条（一条已发布、一条草稿），
    列表里分不清哪份是最终版，读者也不知道该读哪条。
    """
    import json

    day = "2026-11-18"
    body = {"brief_date": day, "focus": "", "refresh": False}  # 测试里不联网采集
    first = client.post("/api/intel/briefs", headers=h_shenyan, json=body).json()
    n1 = _count_on(day)
    second = client.post("/api/intel/briefs", headers=h_shenyan, json=body).json()

    assert second["id"] == first["id"], "应当改写原来那一行"
    assert _count_on(day) == n1, "不能越点越多"
    assert second["created_at"] == first["created_at"], "创建时间不该被重出改掉"
    assert second["updated_at"] >= first["updated_at"]

    row = q1("""SELECT detail FROM audit_log
                 WHERE action = 'intel.regenerate' AND resource_id = ?
                 ORDER BY created_at DESC""", (first["id"],))
    assert row is not None, "重出要留痕"
    detail = json.loads(row["detail"] or "{}")
    assert detail.get("mode") == "rewrite"


def test_published_brief_is_not_overwritten_by_a_failed_model(client, h_shenyan):
    """模型没跑成时，不能把团队已经看得到的稿子换成降级产物。

    测试环境强制 LOCAL_ONLY，网关返回 local → 走的就是这条保护分支。
    """
    before = client.get("/api/intel/today", headers=h_shenyan).json()["brief"]
    after = client.post("/api/intel/briefs", headers=h_shenyan,
                        json={"brief_date": today(), "focus": "", "refresh": False}).json()

    assert after["id"] == before["id"]
    assert after["status"] == "published", "重出不该把已发布稿打回草稿"
    assert after["content_md"] == before["content_md"], "失败的一次出稿不该覆盖正文"
