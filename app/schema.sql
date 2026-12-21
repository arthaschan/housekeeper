-- ============================================================
-- 云舟 AI 工作站 · 数据模型
-- 设计取舍：
-- 1) 不用 ORM：所有查询都要带 tenant_id / ACL 条件，显式 SQL 更易审查。
-- 2) 素材文件与索引分离：document 记录来源与版本，chunk 承担检索。
-- 3) 智能体产出（方案、情报）都是「草稿 → 复核 → 发布」三段式，
--    状态字段不允许绕过复核直接 published。
-- ============================================================

CREATE TABLE IF NOT EXISTS tenant (
    id          TEXT PRIMARY KEY,
    code        TEXT NOT NULL UNIQUE,
    name        TEXT NOT NULL,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS role (
    code        TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    perms       TEXT NOT NULL DEFAULT '[]',
    data_scope  TEXT NOT NULL DEFAULT 'self',   -- all | self
    builtin     INTEGER NOT NULL DEFAULT 0,
    note        TEXT DEFAULT '',
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS employee (
    id            TEXT PRIMARY KEY,
    tenant_id     TEXT NOT NULL REFERENCES tenant(id),
    name          TEXT NOT NULL,
    account       TEXT NOT NULL,
    email         TEXT DEFAULT '',
    mobile        TEXT DEFAULT '',
    password_hash TEXT NOT NULL,
    role_code     TEXT NOT NULL REFERENCES role(code),
    title         TEXT DEFAULT '',
    status        TEXT NOT NULL DEFAULT 'active',
    created_at    TEXT NOT NULL,
    UNIQUE (tenant_id, account)
);

-- ------------------------------------------------------------
-- 知识底座：三类空间（培训 / 方案 / 情报素材）共用一张表，
-- 用 space.kind 区分语义，检索时按空间过滤。
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS knowledge_space (
    id          TEXT PRIMARY KEY,
    tenant_id   TEXT NOT NULL,
    name        TEXT NOT NULL,
    kind        TEXT NOT NULL,                  -- training | proposal | intel
    scope       TEXT NOT NULL DEFAULT 'tenant', -- tenant | private
    description TEXT DEFAULT '',
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS document (
    id           TEXT PRIMARY KEY,
    tenant_id    TEXT NOT NULL,
    space_id     TEXT NOT NULL REFERENCES knowledge_space(id),
    title        TEXT NOT NULL,
    source_type  TEXT NOT NULL DEFAULT 'text',  -- pdf | pptx | docx | md | text | manual
    source_uri   TEXT DEFAULT '',
    acl_scope    TEXT NOT NULL DEFAULT 'tenant',-- tenant | private
    acl_owner_id TEXT,
    version      INTEGER NOT NULL DEFAULT 1,
    status       TEXT NOT NULL DEFAULT 'indexed', -- indexed | pending | archived
    freshness_at TEXT DEFAULT '',
    content_hash TEXT NOT NULL,
    chunk_count  INTEGER NOT NULL DEFAULT 0,
    tags         TEXT NOT NULL DEFAULT '[]',
    uploaded_by  TEXT DEFAULT '',
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_doc_space ON document(space_id, status);

CREATE TABLE IF NOT EXISTS chunk (
    id           TEXT PRIMARY KEY,
    tenant_id    TEXT NOT NULL,
    doc_id       TEXT NOT NULL REFERENCES document(id) ON DELETE CASCADE,
    space_id     TEXT NOT NULL,
    seq          INTEGER NOT NULL DEFAULT 0,
    heading      TEXT DEFAULT '',
    text         TEXT NOT NULL,
    token_len    INTEGER NOT NULL DEFAULT 0,
    embedding    BLOB,
    acl_scope    TEXT NOT NULL DEFAULT 'tenant',
    acl_dept_id  TEXT,
    acl_owner_id TEXT,
    created_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_chunk_doc ON chunk(doc_id);
CREATE INDEX IF NOT EXISTS idx_chunk_space ON chunk(space_id);

-- ------------------------------------------------------------
-- 保险方案制作
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS proposal (
    id          TEXT PRIMARY KEY,
    tenant_id   TEXT NOT NULL,
    created_by  TEXT NOT NULL,
    title       TEXT NOT NULL,
    client      TEXT NOT NULL DEFAULT '{}',     -- 结构化画像：年龄、预算、目标…
    content_md  TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'draft',  -- draft | review | approved | archived
    refs        TEXT NOT NULL DEFAULT '[]',     -- 引用的相似方案 [{doc_id,title,score}]
    model       TEXT DEFAULT '',
    reviewed_by TEXT DEFAULT '',
    review_note TEXT DEFAULT '',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_proposal_owner ON proposal(tenant_id, created_by, status);

-- ------------------------------------------------------------
-- 金融情报
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS intel_source (
    id         TEXT PRIMARY KEY,
    tenant_id  TEXT NOT NULL,
    name       TEXT NOT NULL,
    url        TEXT DEFAULT '',
    kind       TEXT NOT NULL DEFAULT 'regulator', -- regulator | fx | market | company | media
    note       TEXT DEFAULT '',
    enabled    INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);

-- 采集到的单条事实：简报里每一句话都要能指回这里的一条
CREATE TABLE IF NOT EXISTS intel_item (
    id            TEXT PRIMARY KEY,
    tenant_id     TEXT NOT NULL,
    channel       TEXT NOT NULL,                 -- hkma_api | fed_rss | ccpr | info_gov | ia_site
    tier          INTEGER NOT NULL DEFAULT 1,    -- 1 官方原文 | 2 官方衍生 | 3 通讯社 | 4 媒体
    source_name   TEXT NOT NULL,
    title         TEXT NOT NULL,
    url           TEXT NOT NULL,
    published_at  TEXT DEFAULT '',               -- 公告日或数据所属日
    fetched_at    TEXT NOT NULL,
    summary       TEXT DEFAULT '',               -- 原文摘要或结构化数值
    payload       TEXT DEFAULT '{}',             -- 原始字段（JSON），便于复核
    content_hash  TEXT NOT NULL,                 -- 用于去重与「内容有无变化」
    status        TEXT NOT NULL DEFAULT 'new'    -- new | used | ignored
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_item_url ON intel_item(tenant_id, url, content_hash);
CREATE INDEX IF NOT EXISTS idx_item_date ON intel_item(tenant_id, published_at DESC);

-- 采集通道的健康状况：抓不到也要落库，否则永远不知道缺了什么
CREATE TABLE IF NOT EXISTS intel_channel (
    id          TEXT PRIMARY KEY,
    tenant_id   TEXT NOT NULL,
    channel     TEXT NOT NULL,
    source_name TEXT NOT NULL,
    tier        INTEGER NOT NULL DEFAULT 1,
    transport   TEXT NOT NULL DEFAULT 'api',     -- api | rss | html | email | manual
    endpoint    TEXT DEFAULT '',
    last_run_at TEXT DEFAULT '',
    last_ok_at  TEXT DEFAULT '',
    last_error  TEXT DEFAULT '',
    item_count  INTEGER NOT NULL DEFAULT 0,
    enabled     INTEGER NOT NULL DEFAULT 1
);
CREATE UNIQUE INDEX IF NOT EXISTS uq_channel ON intel_channel(tenant_id, channel);

CREATE TABLE IF NOT EXISTS intel_brief (
    id          TEXT PRIMARY KEY,
    tenant_id   TEXT NOT NULL,
    brief_date  TEXT NOT NULL,
    title       TEXT NOT NULL,
    content_md  TEXT NOT NULL DEFAULT '',
    status      TEXT NOT NULL DEFAULT 'draft',   -- draft | approved | published | archived
    sources     TEXT NOT NULL DEFAULT '[]',
    model       TEXT DEFAULT '',
    created_by  TEXT NOT NULL,
    reviewed_by TEXT DEFAULT '',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_brief_date ON intel_brief(tenant_id, brief_date DESC);

-- ------------------------------------------------------------
-- 日程与任务：隐私规则落在 visibility + owner_id 两列上
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS calendar_event (
    id         TEXT PRIMARY KEY,
    tenant_id  TEXT NOT NULL,
    owner_id   TEXT NOT NULL,
    created_by TEXT NOT NULL,
    title      TEXT NOT NULL,
    starts_at  TEXT NOT NULL,
    ends_at    TEXT NOT NULL,
    all_day    INTEGER NOT NULL DEFAULT 0,
    location   TEXT DEFAULT '',
    category   TEXT NOT NULL DEFAULT 'work',     -- work | meeting | training | client | personal
    note       TEXT DEFAULT '',
    visibility TEXT NOT NULL DEFAULT 'self',     -- self 个人日程（仅本人） | company 共享日程（全员可见）
    status     TEXT NOT NULL DEFAULT 'active',   -- active | done | cancelled
    source     TEXT NOT NULL DEFAULT 'manual',   -- manual 成员自建 | import 管理员后台 Excel 导入
    batch_id   TEXT DEFAULT '',                  -- Excel 导入批次
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_event_owner ON calendar_event(tenant_id, owner_id, starts_at);
CREATE INDEX IF NOT EXISTS idx_event_time ON calendar_event(tenant_id, starts_at);
CREATE INDEX IF NOT EXISTS idx_event_shared ON calendar_event(tenant_id, visibility, source, starts_at);

-- 手机日历订阅：每个成员一条私有只读链接（token 即凭证，独立于登录密码，可重置）
CREATE TABLE IF NOT EXISTS calendar_feed (
    employee_id TEXT PRIMARY KEY,
    tenant_id   TEXT NOT NULL,
    token       TEXT NOT NULL UNIQUE,
    created_at  TEXT NOT NULL,
    rotated_at  TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS work_task (
    id          TEXT PRIMARY KEY,
    tenant_id   TEXT NOT NULL,
    owner_id    TEXT NOT NULL,
    created_by  TEXT NOT NULL,
    title       TEXT NOT NULL,
    note        TEXT DEFAULT '',
    due_date    TEXT DEFAULT '',
    priority    TEXT NOT NULL DEFAULT 'normal',  -- high | normal | low
    status      TEXT NOT NULL DEFAULT 'open',    -- open | done | cancelled
    linked_event TEXT DEFAULT '',
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_task_owner ON work_task(tenant_id, owner_id, status);

-- ------------------------------------------------------------
-- 模型配置：deepseek / openai 两家，密钥由管理员在界面填写
-- ------------------------------------------------------------
CREATE TABLE IF NOT EXISTS model_config (
    id         TEXT PRIMARY KEY,
    provider   TEXT NOT NULL,                    -- deepseek | openai
    name       TEXT NOT NULL,                    -- 展示名
    model_id   TEXT NOT NULL,
    base_url   TEXT NOT NULL,
    api_key    TEXT DEFAULT '',
    enabled    INTEGER NOT NULL DEFAULT 0,
    is_default INTEGER NOT NULL DEFAULT 0,
    price_in   REAL NOT NULL DEFAULT 0,          -- 元 / 百万输入 token
    price_out  REAL NOT NULL DEFAULT 0,
    note       TEXT DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS llm_call_log (
    id                TEXT PRIMARY KEY,
    tenant_id         TEXT DEFAULT '',
    model             TEXT DEFAULT '',
    provider          TEXT DEFAULT '',
    task_type         TEXT DEFAULT '',
    prompt_tokens     INTEGER DEFAULT 0,
    completion_tokens INTEGER DEFAULT 0,
    cost_cny          REAL DEFAULT 0,
    latency_ms        INTEGER DEFAULT 0,
    status            TEXT DEFAULT 'ok',         -- ok | fallback | error
    employee_id       TEXT DEFAULT '',
    source            TEXT DEFAULT '',
    created_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    id            TEXT PRIMARY KEY,
    tenant_id     TEXT DEFAULT '',
    actor_id      TEXT DEFAULT '',
    actor_name    TEXT DEFAULT '',
    action        TEXT NOT NULL,
    resource_type TEXT DEFAULT '',
    resource_id   TEXT DEFAULT '',
    detail        TEXT DEFAULT '{}',
    risk          TEXT DEFAULT 'low',
    ip            TEXT DEFAULT '',
    created_at    TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_time ON audit_log(created_at DESC);

CREATE TABLE IF NOT EXISTS app_setting (
    key        TEXT PRIMARY KEY,
    value      TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    updated_by TEXT DEFAULT ''
);

-- ------------------------------------------------------------
-- 检索候选层：大规模语料时不能靠 LIMIT 扫前 600 个块。
-- FTS5 trigram 对中文按 3 字子串匹配（不依赖分词器），只做「召回」，
-- 精排仍由 app/rag/search.py 的 BM25 + 哈希向量 + 标题命中完成。
-- title 必须一起索引：新人常按产品名/试卷名提问（「盈御3」「IIQE 卷一」），
-- 而这些词往往只出现在文件名里，正文一个字都没有。
-- 索引与 chunk 表由 app/db.py 在启动时幂等对齐，增量由下面两个触发器维护。
-- ------------------------------------------------------------
CREATE VIRTUAL TABLE IF NOT EXISTS chunk_fts USING fts5(
    text, heading, title, tokenize='trigram'
);

CREATE TRIGGER IF NOT EXISTS chunk_fts_ai AFTER INSERT ON chunk BEGIN
    INSERT INTO chunk_fts(rowid, text, heading, title)
    VALUES (new.rowid, new.text, new.heading,
            (SELECT title FROM document WHERE id = new.doc_id));
END;

CREATE TRIGGER IF NOT EXISTS chunk_fts_ad AFTER DELETE ON chunk BEGIN
    DELETE FROM chunk_fts WHERE rowid = old.rowid;
END;
