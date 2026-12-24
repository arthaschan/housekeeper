"""种子数据：租户、角色、账号、知识空间、情报来源、教学样板、日程。

导入策略：优先从指定的素材目录复制到本项目的 corpus/，
再建索引；源目录不存在时跳过，只保留样板数据 —— 任何情况下都能起服务。
"""
from __future__ import annotations

import json
import shutil
from datetime import datetime, timedelta
from pathlib import Path

from app import config
from app.core.security import hash_password
from app.db import insert, new_id, now_iso, q, q1, today
from app.llm import registry
from app.modules.loader import read_text, scan
from app.rag.ingest import ingest_document

TENANT_ID = "ten_yunzhou"
#: 素材来源目录：由环境变量 SOURCE_ROOT 指定，缺省时跳过导入（不写死在代码里）
SOURCE_ROOT = Path(config._env("SOURCE_ROOT", str(config.ROOT / "corpus_inbox")))

ROLES = [
    {
        "code": "admin", "name": "系统管理员", "data_scope": "all", "builtin": 1,
        "perms": ["*"],
        "note": "账号、角色、模型密钥、知识库与全部业务数据",
    },
    {
        "code": "gm", "name": "总经理", "data_scope": "all", "builtin": 1,
        "perms": [
            "schedule.write", "schedule.create_for_others",
            "schedule.publish", "kb.read", "proposal.read",
            "proposal.generate", "proposal.review", "proposal.manage",
            "intel.read", "intel.generate", "intel.review", "audit.read",
        ],
        "note": "可查看共享日程、指派任务并审阅方案与情报；个人日程仅本人可见",
    },
    {
        "code": "secretary", "name": "秘书", "data_scope": "self", "builtin": 1,
        "perms": [
            "schedule.view_all", "schedule.write", "schedule.create_for_others",
            "schedule.publish", "kb.read", "proposal.read", "intel.read",
        ],
        "note": "可查看全部共享日程、指派任务，但不触碰方案与情报的审核；个人日程仅本人可见",
    },
    {
        "code": "advisor", "name": "业务", "data_scope": "self", "builtin": 1,
        "perms": ["schedule.write", "kb.read", "proposal.read", "proposal.generate", "intel.read"],
        "note": "只看共享日程与自己的个人日程；可生成方案草稿",
    },
]

USERS = [
    ("admin", "顾行", "系统管理员", "admin", "管账号、角色与模型密钥"),
    ("shenyan", "沈砚", "总经理", "gm", "云舟团队 · 团队负责人"),
    ("xuqing", "许清", "秘书", "secretary", "总经理秘书 · 负责团队排期"),
    ("lingling", "玲玲", "秘书（助理）", "secretary", "助理账号 · 秘书岗位"),
    ("zhouyu", "周予", "资深顾问", "advisor", "MDRT · 高净值客户"),
    ("linche", "林澈", "顾问", "advisor", "储蓄与教育金"),
    ("jiangxiao", "江晓", "新人顾问", "advisor", "入职 3 个月"),
]

INTEL_SOURCES = [
    ("香港保监局 · 新闻稿", "https://www.ia.org.hk/en/infocenter/press_releases.html", "regulator", "监管政策与征费、产品指引的第一来源"),
    ("香港保监局 · 咨询文件", "https://www.ia.org.hk/en/infocenter/consultation_documents.html", "regulator", "征费检讨、规则修订的原文；注意咨询期与生效日是两件事"),
    ("香港金管局 · 新闻稿", "https://www.hkma.gov.hk/eng/news-and-media/press-releases/", "market", "利率、汇率、债券与基建动态"),
    ("国家外汇管理局", "https://www.safe.gov.cn/", "fx", "跨境资金；按款项性质与经办银行要求核对，不作承诺"),
    ("中国货币网 · 人民币中间价", "https://www.chinamoney.com.cn/chinese/bkccrm/", "fx", "中间价口径，与银行成交价不同"),
    ("美联储 · 决议与日历", "https://www.federalreserve.gov/newsevents.htm", "market", "联邦基金利率区间与下次议息日期"),
    ("友邦集团 · 新闻稿", "https://www.aia.com/en/media-centre/press-releases", "company", "集团新业务价值等指标；非保单利益"),
    ("路透 · 市场", "https://www.reuters.com/markets/", "media", "盘中价格只作快照，需注明时点"),
    ("腾讯自选股 · 行情", "https://gu.qq.com/", "market", "美股、港股、A股主要指数；行情为时点快照，非投资建议"),
]

TEACHING_PROPOSALS = [
    {
        "title": "教学样板 A｜35 岁双职工家庭：教育金优先，保障补齐",
        "tags": ["教育金", "家庭保障", "储蓄", "10年缴", "中等预算"],
        "body": """# 教学样板 A｜35 岁双职工家庭：教育金优先，保障补齐

> 本样板为教学用途编写，家庭信息为虚构，不含具体产品名与报价；
> 实际方案须以正式利益说明、核保结论与最新条款为准。

## 客户画像

- 夫妻均 35 岁，孩子 3 岁；家庭年收入约 80 万人民币，房贷余额 260 万。
- 可支配年预算 8 万人民币等值，倾向 10 年缴费，币种接受美元。
- 已有保障：夫妻各有公司团险，无个人重疾与定期寿险。
- 关注点：孩子 18 岁上大学的教育金；「怕锁太久，中间要用钱取不出来」。

## 需求判断

1. 第一优先级不是收益，是**把用款时间锁死**：孩子 15 年后用款，教育金账户的提取点必须早于或等于用款年。
2. 夫妻收入是唯一现金流来源，房贷未清，**定期寿险缺口**先补，保额覆盖房贷余额 + 5 年家庭支出。
3. 预算 8 万里，建议 5 万进长期储蓄、1.5 万进保障、1.5 万留应急，避免缴费压力导致中途退保。
4. 客户说「怕锁太久」，实际是担心流动性 —— 用「分层」回答：短期备用金放银行，长期账户只放确定不动的钱。

## 方案结构

| 层 | 作用 | 大致占比 | 期限 | 备注 |
| --- | --- | --- | --- | --- |
| 应急层 | 6 个月家庭支出 | 不计入保费 | 活期/货基 | 不放进保单 |
| 保障层 | 定期寿险 + 重疾 | 约 20% | 20–25 年 | 保额优先于返还 |
| 教育层 | 保证型储蓄，15 年后分批提取 | 约 65% | 10 年缴 | 提取点对齐 18/19/20 岁 |
| 弹性层 | 少量权益类，可选 | 约 15% | 10 年以上 | 波动自担，不承诺 |

## 用款时间轴

| 年份 | 事件 | 预计用款 | 来源 |
| --- | --- | --- | --- |
| 第 15 年 | 大学第一年 | 约 15 万 | 教育层第一笔 |
| 第 16–18 年 | 学费与生活费 | 每年约 12 万 | 教育层分批 |
| 第 20 年 | 房贷尾款准备 | 视剩余本金 | 保障层之外的现金流 |
| 第 25 年 | 退休准备启动 | 视结余 | 弹性层转长期 |

## 与客户沟通的要点

- 先问「这笔钱最晚哪一年要用」，再谈产品；顺序反了就会被当成推销。
- 对「怕锁太久」的回应：先把可能要动的钱拿出来，剩下的才谈长期。
- 分红与非保证利益分别展示，不把演示当承诺。

## 复核要点

- 缴费期与家庭现金流是否匹配（房贷利率上调情景）。
- 受保人顺序、受益人安排是否与家庭结构一致。
- 币种与未来用款地是否一致；跨境汇出按当时规定与银行要求。
""",
    },
    {
        "title": "教学样板 B｜45 岁企业主：退休现金流与传承顺序",
        "tags": ["退休", "传承", "高净值", "5年缴", "高预算"],
        "body": """# 教学样板 B｜45 岁企业主：退休现金流与传承顺序

> 本样板为教学用途编写，人物与数字为虚构，不含具体产品名与报价。

## 客户画像

- 45 岁，制造业企业主，配偶 42 岁，两名子女（12 岁、8 岁）。
- 企业年利润波动大，个人可支配资金约 300 万，倾向 5 年缴、年缴 30 万。
- 已有保障：企业团险、个人重疾各一份；无系统性的退休现金流安排。
- 关注点：60 岁后每年有稳定现金；子女教育与传承不被企业经营风险牵连。

## 需求判断

1. 企业主的核心风险是**资产混同**：个人与公司账目不清，一旦经营波动会波及家庭。
   方案要先把「家庭确定支出」独立出来，再谈增值。
2. 退休现金流用「确定给付」打底，非保证部分只作补充，避免把演示当收入。
3. 传承顺序要先定：给谁、什么时候给、给的时候子女是否具备管理能力。
   保险只是工具之一，遗嘱与信托安排需与律师协同，不在本方案范围内承诺。
4. 5 年缴对现金流要求高，需确认企业分红年度是否稳定；不稳定则改 10 年缴。

## 方案结构

| 层 | 作用 | 大致占比 | 期限 | 备注 |
| --- | --- | --- | --- | --- |
| 现金流底座 | 60 岁起每年固定领取 | 约 55% | 5 年缴 | 以合同保证部分测算 |
| 传承层 | 终身寿险，指定受益人 | 约 30% | 5–10 年缴 | 与遗嘱口径一致 |
| 医疗补充 | 高端医疗/重疾加保 | 约 10% | 年度 | 核保看体检结果 |
| 流动性 | 保留企业备用金 | 约 5% | — | 不投入保单 |

## 用款时间轴

| 年份 | 事件 | 预计用款 | 来源 |
| --- | --- | --- | --- |
| 第 5 年 | 缴清 | — | — |
| 第 15 年 | 60 岁起每年领取 | 每年约 20 万 | 现金流底座 |
| 第 15–25 年 | 子女成家支持 | 视情况 | 流动性 + 部分领取 |
| 不确定 | 身故传承 | 保额 | 传承层，指定受益人 |

## 与客户沟通的要点

- 不用「避债避税」这类绝对表述；只说清楚合同权利与法律边界。
- 传承话题先问「希望子女什么时候拿到、以什么方式拿」，再谈工具。
- 企业现金流不稳定时，主动把 5 年缴改成 10 年缴，比硬撑更专业。

## 复核要点

- 保费来源是否为企业分红、是否存在账目混同。
- 受益人与遗嘱是否一致；跨境身份与税务居民状态。
- 高保额核保要求（体检、财务核保）。
""",
    },
    {
        "title": "教学样板 C｜28 岁单身专业人士：先保障，后储蓄",
        "tags": ["重疾", "定期寿险", "低预算", "新人客户"],
        "body": """# 教学样板 C｜28 岁单身专业人士：先保障，后储蓄

> 本样板为教学用途编写，人物与数字为虚构，不含具体产品名与报价。

## 客户画像

- 28 岁，单身，咨询行业，年收入约 45 万人民币，无房贷，父母尚未退休。
- 可支配预算每年 3 万，倾向短缴费期，对「先买保障还是先存钱」没有判断。
- 已有保障：仅公司团险；无个人重疾与寿险。
- 关注点：万一重病收入中断；不想被长期缴费绑住。

## 需求判断

1. 这个阶段的核心是**保额效率**：同样 3 万预算，先做高保额定期重疾 + 定期寿险，
   比买返还型产品更能在出险时解决问题。
2. 单身、父母未退休，寿险保额只需覆盖父母赡养与负债，不必过高。
3. 储蓄需求真实存在，但优先级低于保障；建议 2 年后收入稳定再启动长期储蓄。
4. 客户怕「被绑住」，用短缴费期 + 明确退出成本回答，而不是回避。

## 方案结构

| 层 | 作用 | 大致占比 | 期限 | 备注 |
| --- | --- | --- | --- | --- |
| 医疗 | 住院/手术补充 | 约 25% | 年度 | 与团险衔接，避免重复 |
| 重疾 | 收入替代，保额 3–5 倍年收入 | 约 55% | 20 年定期 | 保额优先 |
| 寿险 | 父母赡养 + 负债 | 约 20% | 20 年定期 | 单身阶段够用即可 |
| 储蓄 | 暂缓 | 0% | — | 2 年后再评估 |

## 用款时间轴

| 年份 | 事件 | 预计用款 | 来源 |
| --- | --- | --- | --- |
| 随时 | 重疾确诊 | 保额一次性 | 重疾层 |
| 随时 | 身故 | 保额 | 寿险层 |
| 第 2 年 | 复盘，启动储蓄 | 视收入 | 新增预算 |

## 与客户沟通的要点

- 先算「如果明天住院，收入能撑几个月」，让客户自己得出结论。
- 明确说明定期险到期后的缺口，不隐瞒「便宜是因为不返还」。
- 不贬低储蓄型产品，只说明当前阶段的优先级。

## 复核要点

- 团险保障范围与个人险是否重复。
- 健康告知是否完整（这类客户最容易漏告知）。
- 受益人填写。
""",
    },
]


def _mk_roles() -> None:
    for r in ROLES:
        if q1("SELECT code FROM role WHERE code = ?", (r["code"],)):
            continue
        insert(
            "role",
            {
                "code": r["code"],
                "name": r["name"],
                "perms": json.dumps(r["perms"], ensure_ascii=False),
                "data_scope": r["data_scope"],
                "builtin": r["builtin"],
                "note": r["note"],
                "created_at": now_iso(),
            },
        )


def _insert_user(account: str, name: str, title: str, role: str) -> None:
    insert(
        "employee",
        {
            "id": new_id("emp"),
            "tenant_id": TENANT_ID,
            "name": name,
            "account": account,
            "email": f"{account}@yunzhou.example",
            "mobile": "",
            "password_hash": hash_password("123456"),
            "role_code": role,
            "title": title,
            "status": "active",
            "created_at": now_iso(),
        },
    )


def _mk_users() -> None:
    for account, name, title, role, note in USERS:
        if q1("SELECT id FROM employee WHERE tenant_id = ? AND account = ?", (TENANT_ID, account)):
            continue
        _insert_user(account, name, title, role)


def ensure_builtin_accounts() -> list[str]:
    """已有数据库补齐后来新增的内置账号（如助理账号 lingling）；幂等。

    只在租户已存在时补账号，缺角色就跳过——不覆盖任何已有账号的密码或岗位设置。
    """
    if not q1("SELECT id FROM tenant WHERE id = ?", (TENANT_ID,)):
        return []
    added: list[str] = []
    for account, name, title, role, note in USERS:
        if q1("SELECT id FROM employee WHERE tenant_id = ? AND account = ?", (TENANT_ID, account)):
            continue
        if not q1("SELECT code FROM role WHERE code = ?", (role,)):
            continue
        _insert_user(account, name, title, role)
        added.append(account)
    return added


def _mk_spaces() -> dict:
    wanted = [
        ("training", "培训知识库", "tenant", "MDRT 讲义、团队课件、培训方法与话术"),
        ("proposal", "保险方案库", "tenant", "已交付方案与教学样板，用于相似案例检索"),
        ("intel", "金融情报素材", "tenant", "已审简报与待审草稿，作为写法与来源范本"),
    ]
    out = {}
    for kind, name, scope, desc in wanted:
        row = q1("SELECT * FROM knowledge_space WHERE tenant_id = ? AND kind = ?", (TENANT_ID, kind))
        if not row:
            sid = new_id("spc")
            insert(
                "knowledge_space",
                {
                    "id": sid, "tenant_id": TENANT_ID, "name": name, "kind": kind,
                    "scope": scope, "description": desc, "created_at": now_iso(),
                },
            )
            out[kind] = sid
        else:
            out[kind] = row["id"]
    return out


def _mk_sources() -> None:
    if q1("SELECT id FROM intel_source LIMIT 1"):
        return
    for name, url, kind, note in INTEL_SOURCES:
        insert(
            "intel_source",
            {
                "id": new_id("src"), "tenant_id": TENANT_ID, "name": name, "url": url,
                "kind": kind, "note": note, "enabled": 1, "created_at": now_iso(),
            },
        )


def _copy_corpus() -> dict:
    """把指定素材复制进项目 corpus/，返回各类目的落盘路径。"""
    mapping = {
        "training": ("01培训知识库", config.CORPUS_DIR / "培训知识库"),
        "intel": ("03金融情报", config.CORPUS_DIR / "金融情报"),
    }
    result: dict[str, Path] = {}
    for kind, (src_name, dest) in mapping.items():
        src = SOURCE_ROOT / src_name
        dest.mkdir(parents=True, exist_ok=True)
        if src.exists():
            for f in src.rglob("*"):
                if not f.is_file() or f.name.startswith(".") or f.suffix.lower() in ("", ".zip"):
                    continue
                if f.suffix.lower() not in (".pdf", ".pptx", ".docx", ".md", ".txt"):
                    continue
                target = dest / f.name
                if not target.exists():
                    try:
                        shutil.copy2(f, target)
                    except Exception as e:  # noqa: BLE001
                        print(f"[seed] 复制失败 {f.name}: {e}")
        result[kind] = dest
    return result


def _ingest_folder(space_id: str, folder: Path, *, uploaded_by: str, tags: list[str]) -> dict:
    stats = {"files": 0, "chunks": 0, "empty": []}
    for path in scan(folder):
        text = read_text(path)
        if not text.strip():
            stats["empty"].append(path.name)
            continue
        try:
            res = ingest_document(
                tenant_id=TENANT_ID,
                space_id=space_id,
                title=path.stem,
                content=text,
                source_type=path.suffix.lower().lstrip("."),
                source_uri=str(path),
                tags=tags,
                uploaded_by=uploaded_by,
            )
            if not res["deduped"]:
                stats["files"] += 1
                stats["chunks"] += res["chunks"]
        except Exception as e:  # noqa: BLE001
            print(f"[seed] 入库失败 {path.name}: {e}")
    return stats


def _mk_teaching_proposals(space_id: str) -> dict:
    folder = config.CORPUS_DIR / "保险方案"
    folder.mkdir(parents=True, exist_ok=True)
    stats = {"files": 0, "chunks": 0}
    for item in TEACHING_PROPOSALS:
        fname = item["title"].replace("｜", "-").replace("/", "-") + ".md"
        path = folder / fname
        if not path.exists():
            path.write_text(item["body"], encoding="utf-8")
        try:
            res = ingest_document(
                tenant_id=TENANT_ID,
                space_id=space_id,
                title=item["title"],
                content=item["body"],
                source_type="md",
                source_uri=str(path),
                tags=item["tags"],
                uploaded_by="seed",
            )
            if not res["deduped"]:
                stats["files"] += 1
                stats["chunks"] += res["chunks"]
        except Exception as e:  # noqa: BLE001
            print(f"[seed] 样板入库失败: {e}")
    return stats


def _mk_schedule() -> dict:
    if q1("SELECT id FROM calendar_event LIMIT 1"):
        return {"events": 0, "tasks": 0}
    emp = {
        r["account"]: r["id"]
        for r in q("SELECT account, id FROM employee WHERE tenant_id = ?", (TENANT_ID,))
    }
    base = datetime.now().replace(hour=0, minute=0, second=0, microsecond=0)

    def iso(days: int, hh: int, mm: int = 0) -> str:
        return (base + timedelta(days=days, hours=hh, minutes=mm)).isoformat()

    events = [
        ("shenyan", "shenyan", "区域周会 · 上周数据与本周动作", iso(0, 9, 30), iso(0, 11, 0), "meeting", "company", "会议室 A / 线上同步"),
        ("shenyan", "xuqing", "高净值客户面谈 · 陈先生（教育金）", iso(1, 14, 0), iso(1, 15, 30), "client", "self", "中环办公室"),
        ("shenyan", "shenyan", "培训复盘 · 最后一公里课件", iso(2, 16, 30), iso(2, 18, 0), "training", "company", "线上"),
        ("xuqing", "xuqing", "新人陪访安排 · 江晓", iso(1, 10, 0), iso(1, 11, 0), "work", "company", "会议室 B"),
        ("xuqing", "xuqing", "客户资料归档与脱敏检查", iso(3, 15, 0), iso(3, 16, 30), "work", "self", ""),
        ("zhouyu", "zhouyu", "客户 KYC · 制造业企业主", iso(1, 11, 0), iso(1, 12, 0), "client", "self", "客户公司"),
        ("linche", "linche", "续保跟进 · 本周到期名单", iso(0, 15, 30), iso(0, 17, 0), "work", "self", ""),
        ("jiangxiao", "jiangxiao", "三分钟自我介绍演练", iso(0, 18, 0), iso(0, 19, 0), "training", "self", "线上"),
        ("jiangxiao", "xuqing", "陪访 · 周予带教", iso(1, 11, 0), iso(1, 12, 0), "client", "company", "客户公司"),
    ]
    for owner, creator, title, s, e, cat, vis, loc in events:
        insert(
            "calendar_event",
            {
                "id": new_id("evt"), "tenant_id": TENANT_ID, "owner_id": emp[owner],
                "created_by": emp[creator], "title": title, "starts_at": s, "ends_at": e,
                "all_day": 0, "location": loc, "category": cat, "note": "",
                "visibility": vis, "status": "active",
                "created_at": now_iso(), "updated_at": now_iso(),
            },
        )

    tasks = [
        ("jiangxiao", "xuqing", "完成三分钟自我介绍逐字稿（一事实一生活例一追问）", (base + timedelta(days=2)).strftime("%Y-%m-%d"), "high"),
        ("linche", "linche", "整理本周客户异议清单，挑 3 条做示范话术", (base + timedelta(days=3)).strftime("%Y-%m-%d"), "normal"),
        ("zhouyu", "zhouyu", "准备教育金对比表（同年龄、同币种、同缴费期）", (base + timedelta(days=1)).strftime("%Y-%m-%d"), "high"),
        ("shenyan", "shenyan", "审阅本周金融情报稿，确认口径与待核实项", (base + timedelta(days=1)).strftime("%Y-%m-%d"), "high"),
        ("xuqing", "shenyan", "把下周客户面谈排进日程并通知顾问", (base + timedelta(days=4)).strftime("%Y-%m-%d"), "normal"),
    ]
    for owner, creator, title, due, pri in tasks:
        insert(
            "work_task",
            {
                "id": new_id("tsk"), "tenant_id": TENANT_ID, "owner_id": emp[owner],
                "created_by": emp[creator], "title": title, "note": "", "due_date": due,
                "priority": pri, "status": "open", "linked_event": "",
                "created_at": now_iso(), "updated_at": now_iso(),
            },
        )
    return {"events": len(events), "tasks": len(tasks)}


def _seed_briefs() -> dict:
    """把原始简报（已审 / 待审）落成情报记录，页面一打开就有真内容。"""
    if q1("SELECT id FROM intel_brief LIMIT 1"):
        return {"briefs": 0}
    author = q1("SELECT id FROM employee WHERE tenant_id = ? AND account = 'shenyan'", (TENANT_ID,))
    author_id = (author or {}).get("id") or "seed"
    folder = config.CORPUS_DIR / "金融情报"
    n = 0
    for path in scan(folder):
        if path.suffix.lower() != ".md":
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        if not text.strip():
            continue
        # 文件名以日期开头，如 2026-11-26_港险与市场简报_审阅版.md
        date_part = path.stem[:10] if path.stem[:4].isdigit() else today()
        is_approved = "已审" in str(path) or "审阅版" in path.stem
        title = path.stem
        bid = new_id("brf")
        insert(
            "intel_brief",
            {
                "id": bid, "tenant_id": TENANT_ID, "brief_date": date_part, "title": title,
                "content_md": text, "status": "published" if is_approved else "draft",
                "sources": "[]", "model": "seed-file",
                "created_by": author_id, "reviewed_by": author_id if is_approved else "",
                "created_at": now_iso(), "updated_at": now_iso(),
            },
        )
        n += 1
    return {"briefs": n}


def seed_all() -> dict:
    insert(
        "tenant",
        {"id": TENANT_ID, "code": "yunzhou", "name": "云舟保险团队", "created_at": now_iso()},
    )
    _mk_roles()
    _mk_users()
    registry.seed_models()
    spaces = _mk_spaces()
    _mk_sources()

    if config.DEMO_MODE:
        # 演示系统：知识库里只有内置的演示问答（5–10 组），
        # 不复制、不导入任何正式团队的培训资料 / 情报 / 教学样板。
        from app.demo_seed import seed_demo_kb

        demo_stats = seed_demo_kb(spaces["training"])
        sched = _mk_schedule()
        info = {
            "users": len(USERS),
            "demo_kb": demo_stats,
            "schedule": sched,
            "today": today(),
        }
        print(f"[seed] {info}")
        return info

    folders = _copy_corpus()
    train_stats = _ingest_folder(spaces["training"], folders["training"], uploaded_by="seed", tags=["培训", "MDP"])
    intel_stats = _ingest_folder(spaces["intel"], folders["intel"], uploaded_by="seed", tags=["情报", "范本"])
    prop_stats = _mk_teaching_proposals(spaces["proposal"])
    sched = _mk_schedule()
    briefs = _seed_briefs()

    info = {
        "users": len(USERS),
        "training": train_stats,
        "intel": intel_stats,
        "proposal": prop_stats,
        "schedule": sched,
        "briefs": briefs,
        "today": today(),
    }
    print(f"[seed] {info}")
    return info
