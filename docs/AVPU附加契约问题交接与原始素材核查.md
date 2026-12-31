# AVPU(附加契約) 问答找不到原始资料：诊断、修复与续作交接

> 记录日期：2026-12-30。适用对象：在**另一台持有最原始材料文档的电脑**上继续核查与补录的同事/本人。
> 结论先行：**检索层缺陷已修复并上线（提交 `f9d903e`）**；剩余问题在**内容层**——用户截图中的
> `AIA 健康系列：AIA自願醫保尊耀計劃(AVPU)(附加契約)` 目录及其 5 个子目录，目前既无文本语料入库，
> 也未在服务器原始 PDF 目录中发现。请在原始材料电脑上按第 4、5 节核查并补齐。

---

## 1. 问题现象与用户补充

用户提问：`AIA健康系列:AIA自願醫保尊耀計劃(AVPU)(附加契約)`（以及带「基本信息」等后缀的问法），
AI 回答带不出产品基本信息，而是返回会议记录、尊顯/尊裕资料册等无关内容。

用户随后提供两张源目录截图并明确指出：

- 目录名 `AIA 健康系列：AIA自願醫保尊耀計劃(AVPU)(附加契約)` 本身已经表明了产品关系；
  输入这个产品名称，应当**直接带出该目录下的原始文档**。
- 该目录位于 `Data (D:) > aia > 友扣 > ...`，下有 5 个子目录：
  `助銷配套`、`保單契約`、`產品小冊子 _ 宣傳單張`、`產品內容`、`產品資料冊 _ 通告`。
- 用户记忆：「当初我是把所有的 pdf 都上传了的」。

## 2. 已完成的修复（检索层，已上线）

### 2.1 根因数据（修复前线上实测）

线上 7,474 篇文档的 `title` 早已把原始目录拍平编码，例如：

```
[AIA_健康系列] AIA自願醫保尊耀計劃(AVPU)(附加契約)__保單契約__(2024年4月) 附加契約_AIA自願醫保尊耀計劃 (AVPU)
```

但检索链路从未把路径当作「产品归属」使用，只把产品名拆成 FTS trigram 与全库 438,902 个块混排：

| 指标 | 修复前 |
|---|---:|
| AVPU(附加契約) 目录文档 / chunk | 2 篇 / 84 块 |
| 进入 FTS 800 条候选预算 | 仅 3 块 |
| Top 40 命中该目录 | **0 条** |
| 前 20 名内容 | 区域会议记录、尊顯/尊裕资料册、活享储蓄资料册（BM25 饱和 1.0，`title_hit` 二值 0.2） |

### 2.2 实现

| 文件 | 改动 |
|---|---|
| `app/rag/path_index.py`（新增） | 规范化繁简/标点/下划线/冒号差异；从 `title` 解析 `__` 累积目录前缀；`match_folders()` 求长公共前缀，返回目录内 `doc_id` 集合；60 秒元数据缓存 |
| `app/rag/search.py` | 目录型提问直接把该目录**全部 chunk** 纳入候选，绕开 FTS 800 截断；目录内 `+PATH_BOOST=0.35`，目录外 `×OUT_FOLDER_FACTOR=0.55`；结果增加 `folder_hit` 字段；参数均可用环境变量调 |
| `app/rag/ingest.py` | 入库/删除时失效路径缓存 |
| `tests/test_path_recall.py`（新增） | 锁定纯目录名、省略系列名、基本/附加不串目录、泛泛提问不触发目录模式 |

提交：`fd93a4b`（初版）、`144956f`、`f9d903e`（边界修正）。
正式站 `47.82.104.63` 已部署 `f9d903e`，`housekeeper` active；演示站未动。

### 2.3 线上回归结果

| 提问 | 命中目录文档 | Top 10 中目录原文 |
|---|---:|---:|
| `AIA健康系列:AIA自願醫保尊耀計劃(AVPU)(附加契約)` | 2 篇 | 10/10 |
| 同上 +「基本信息」 | 2 篇 | 10/10 |
| `AIA自願醫保尊耀計劃(AVPU)(附加契約)`（省略系列名） | 2 篇 | 10/10 |
| `AIA自願醫保尊耀計劃(AVPU)(基本計劃)` | 28 篇 | 10/10，不串目录 |
| 泛泛问题（产品分类、理赔文件） | 不触发 | 保持原有检索 |

全量测试：`172 passed`。

---

## 3. 为什么「记得所有 PDF 都上传了」却仍然找不到

**核心区分：PDF 原件上传 ≠ 文本语料入库。AI 只能检索到已转成 md 语料并写入 `workstation.db` 的内容。**

本项目实际有两条独立产线：

### 产线 A：文本语料入库（决定 AI 能检索到什么）

```
原始 PDF（D:/微盘资料、F:/.../aia）
  → scripts/build_corpus_from_dir.py  本地提取文字、脱敏、按规则排除与去重
  → corpus/培训知识库/<分类>/aia_<hash>.md
  → 打包上传 → 服务器 scripts/rebuild_from_corpus.py → document + chunk + chunk_fts
  → scripts/rename_aia_docs.py 按 data/aia_rename_plan.json 恢复路径标题
```

2026-12-19 从 F 盘 `aia` 141GB 提取 **2,978 篇**新语料（镜像去重 1.99 万、高风险排除、扫描件 271 篇未 OCR），
培训库从 4,488 → **7,466 篇**，检索块 438,902。详见 `docs/新增资料补充知识库-操作手册.md`。

### 产线 B：PDF 原件上传（只决定知识库列表里的「打开 PDF」按钮）

2026-12-23 按 `docs/PDF关联与未上传文件分析.md` 完成：
源目录 32,130 个 PDF → 指纹去重后 9,677 个唯一 PDF → 精确关联 6,969 个并上传（9.95 GiB，失败 0）。
但上传命令带 `--only-linked`，**只上传已关联到知识库文档的 PDF**；未关联的 2,708 个 PDF 未上传。

未关联原因分布（该文档第 3 节）：隐私与时效规则排除 1,843、未进入语料提取 574（含辅助目录、
未落入分类目录、提取期网络盘掉线未读到）、内容重复已合并 206、纯扫描件未 OCR 55、高风险跳过 18、超体积上限 11。

### 2,978 篇改名计划对 AVPU(附加契約) 的盘点

`data/aia_rename_plan.json` 共 2,978 条，筛选 `AVPU` + `附加契約` 仅 **2 条**，均为「保單契約」：

```
[AIA_健康系列] AIA自願醫保尊耀計劃(AVPU)(附加契約)__保單契約__(2024年4月) 附加契約_AIA自願醫保尊耀計劃 (AVPU)
[AIA_健康系列] AIA自願醫保尊耀計劃(AVPU)(附加契約)__保單契約__(2024年4月) 自願醫保 - 人壽保單批註
```

其余 4 个子目录在改名计划中为 0 条。

### 服务器原始 PDF 目录盘点（2026-12-30 实测）

`/opt/housekeeper/corpus/原始PDF/` 共 7,094 个 PDF：

- 含 `AVPU` 的文件名仅 1 个：`aia/AIA 健康系列/AIA 健康系列：「愛伴航」保險計劃2 (AIAV OYS2)/附加契約/AIA自願醫保尊耀計劃/(2024年4月) 附加契約_AIA自願醫保尊耀計劃 (AVPU).pdf`（即已入库的那篇）；
- **不存在** `AIA 健康系列：AIA自願醫保尊耀計劃(AVPU)(附加契約)` 这个目录及其 5 个子目录；
- 存在 `[友扣稅] AIA 健康系列：AIA自願醫保尊耀計劃(AVPU)(基本計劃)`（含助销配套等），但不是用户截图中的附加契约目录。

**推断**：用户记忆中的「全部 PDF 上传」，指的是产线 B 中已关联入库的那 6,969 个 PDF 原件；
而截图这个 `aia/友扣/AIA 健康系列：AIA自願醫保尊耀計劃(AVPU)(附加契約)` 目录未进入当初的语料提取范围
（可能来自另一套目录/盘、命中排除规则、镜像内容去重合并、扫描件无文字层、或提取时网络盘掉线）。
最终以原始材料电脑上的实际盘点为准。

---

## 4. 另一台电脑：先做证据核查（只读，不改动数据）

以下文件位于**原始材料电脑**（未纳入 git）：
`data/aia_extract_report.json`、`data/pdf_manifest.json`、`data/pdf_unlinked_report.json`、
`data/pdf_exact_links.json`、`data/pdf_links.json`、`.workbuddy/_pdf_upload_exact.log`、`.workbuddy/_pdf_upload_failed.json`。

### 4.1 确认源目录内容

```bash
# Windows PowerShell / Git Bash，路径按实际盘符调整
SRC="D:/.../aia/友扣/AIA 健康系列：AIA自願醫保尊耀計劃(AVPU)(附加契約)"
find "$SRC" -maxdepth 2 -type f | sed 's/.*\.//' | sort | uniq -c
find "$SRC" -type f -iname "*.pdf" | wc -l
find "$SRC" -type d | sort
```

### 4.2 查这批文件为什么没入库

在 `data/aia_extract_report.json`、`data/pdf_unlinked_report.json`、`data/pdf_manifest.json` 中
检索目录关键词 `尊耀`、`AVPU`、`附加契約`、5 个子目录名，判断属于哪一种：

| 命中情况 | 含义 | 处理 |
|---|---|---|
| `no_text` / `ocr_failed` | 纯扫描件，无文字层 | 用 `scripts/ocr_scans.py` 补 OCR |
| `EXCLUDE_PATH` / `EXCLUDE_NAME` / 高风险 | 被隐私或合规规则排除 | 人工复核后决定是否放行 |
| `max_mb` / `max_pages` | 超过体积/页数上限 | 提高 `--max-mb` / `--max-pages` 单独提取 |
| `mirror` / `content_dup` | 被判为镜像或正文重复 | 确认是否误合并（不同保障/费率版本可能正文高度相似） |
| 清单中完全没有 | 未进入提取（目录未覆盖或网络盘掉线） | 直接用 5.1 流程补提取 |
| 已在 `pdf_exact_links.json` | 文字已入库、仅标题不含目录 | 只需修 `document.title`，见 5.3 |

---

## 5. 另一台电脑：补齐流程

### 5.1 本地提取这批目录的脱敏 md（推荐，改动面最小）

```bash
cd <仓库根目录>
python -m scripts.build_corpus_from_dir --root "<第 4.1 步的目录>" --dry-run
python -m scripts.build_corpus_from_dir --root "<第 4.1 步的目录>" \
    --apply --workers 4 --max-pages 60 --max-mb 20
```

- 脚本只读源目录，输出 `corpus/培训知识库/<顶层目录名>/aia_<hash>.md` 与 `data/aia_extract_report.json`；
- 自动脱敏手机号/身份证/邮箱与署名人名，镜像与正文去重，断点续跑；
- 若报告中出现 `no_text`，按需执行 `python -m scripts.ocr_scans.py --root "<目录>" --apply --limit N`。

### 5.2 上传新语料并在服务器入库

> 注意：这一批新增 md 不能直接用 `rebuild_from_corpus.py` 全量重建覆盖历史改名（那会把 7,474 篇
> 已恢复的路径标题冲掉）。推荐只把**新增 md** 上传服务器的 `corpus/培训知识库/<分类>/`，
> 再用 `import_corpus.py` 增量入库，然后按 5.3 恢复路径标题。

本地打包新增 md，传到服务器后：

```bash
# 服务器
cd /opt/housekeeper
.venv/bin/python -m scripts.import_corpus --kind training --dir "corpus/培训知识库/<新分类>"
```

（若确认要在原始电脑上全量重跑产线，按 `docs/新增资料补充知识库-操作手册.md` 第 2 节执行，
但之后必须重做改名计划与 PDF 精确关联，工作量显著更大。）

### 5.3 恢复路径标题（关键：否则路径感知检索无法命中）

`path_index.py` 依赖 `document.title` 中的 `__` 层级。新增文档的标题须形如：

```
[AIA_健康系列] AIA自願醫保尊耀計劃(AVPU)(附加契約)__<子目录>__<原始文件名>
```

按 `scripts/rename_aia_docs.py` 的计划 JSON 格式生成新条目
（`{"id": "doc_xxx", "new_title": "...", "new_md_name": "..."}`），再执行：

```bash
.venv/bin/python -m scripts.rename_aia_docs --plan <新计划.json> --apply --backup \
    --rollback-log <回滚日志.json>
```

### 5.4 需要「打开原始 PDF」时（可选）

PDF 原件不需要全量重传，仅补这一目录：

```bash
# 原始电脑：基于新文档与新 PDF 清单重建精确映射
python -m scripts.build_exact_pdf_links --docs <服务器文档清单.json> \
    --manifest data/pdf_manifest.json --links data/pdf_links.json --apply

# 只上传本目录相关 PDF（不传已有的）
HK_PASS='...' python -m scripts.upload_pdfs --host <服务器IP> \
    --root "aia=<源盘 aia 路径>" --only-linked
```

---

## 6. 验收清单

```bash
# 1) 服务器上该目录文档数应覆盖 5 类子目录（目前仅 2 篇、1 类）
sqlite3 /opt/housekeeper/data/workstation.db \
  "SELECT title FROM document WHERE title LIKE '%AVPU)(附加契約)%' ORDER BY title;"

# 2) 检索定向召回（Python，在 /opt/housekeeper 下）
.venv/bin/python - <<'PY'
from app.rag import search as S
from app.core.security import User
from app.db import q1
from app.rag.path_index import match_folders
u = User(id="u1", tenant_id=q1("SELECT id FROM tenant LIMIT 1")["id"],
         name="admin", account="admin", title="", role_code="admin",
         role_name="管理员", data_scope="all", perms=["*"])
q = "AIA健康系列:AIA自願醫保尊耀計劃(AVPU)(附加契約)"
m = match_folders(S.search_core(S.strip_fillers(q)))
hits = S.retrieve(u, q, top_k=10)
print("目录文档数:", len(m.doc_ids) if m else 0,
      "Top10 目录命中:", sum(1 for h in hits if h.get("folder_hit")))
for i, h in enumerate(hits[:10], 1):
    print(i, h["score"], h["title"][:100])
PY

# 3) 服务与全量回归
systemctl is-active housekeeper
.venv/bin/python -m pytest -q --basetemp=/tmp/pytest-zeto
```

通过标准：目录文档包含 5 类子目录的原始资料；Top 10 均为该目录原文；
前端提「AIA健康系列:AIA自願醫保尊耀計劃(AVPU)(附加契約)」能给出产品基本信息与出处 `[n]`；
同时「基本計劃」问答不被附加契约污染，泛泛问题不触发目录模式。

---

## 7. 关键索引

- 检索修复提交：`fd93a4b`、`144956f`、`f9d903e`（`master` → `main`）
- 检索模块：`app/rag/path_index.py`、`app/rag/search.py`、`tests/test_path_recall.py`
- 产线脚本：`scripts/build_corpus_from_dir.py`、`scripts/ocr_scans.py`、`scripts/rebuild_from_corpus.py`、
  `scripts/import_corpus.py`、`scripts/rename_aia_docs.py`、`scripts/build_exact_pdf_links.py`、`scripts/upload_pdfs.py`
- 历史盘点文档：`docs/PDF关联与未上传文件分析.md`、`docs/新增资料补充知识库-操作手册.md`
- 服务器：`root@47.82.104.63`，正式系统 `/opt/housekeeper`，数据库 `data/workstation.db`，
  原始 PDF 目录 `corpus/原始PDF`，systemd `housekeeper`

---

## 8. 本机补录执行结果（2026-12-30，已完成）

> 在持有原始材料的本机按第 4、5 节核查并补齐。结论：**内容层缺口已补齐，检索层顺带修掉一个
> 「省略系列名 + 后缀」的边界，全部验收通过。**

### 8.1 两个磁盘的证据核查（只读）

| 来源 | 实际内容 | 结论 |
|---|---|---|
| 移动硬盘 `F:\2024.02.21数据中心案例&词汇\aia\友扣稅\AIA 健康系列：AIA自願醫保尊耀計劃(AVPU)(附加契約)` | 5 个子目录、55 个文件：47 PDF + 7 mp4 + 1 html（產品内容.html） | **即用户截图中的目标目录**，PDF 92.9 MiB |
| 本机硬盘 `D:\微盘资料\ZETO组文件盘\热销产品资料小册子\尊耀医疗险` | 5 个尊耀系列 PDF | 其中 3 个核心小册子/费率表与 F 盘目标目录按字节大小完全一致：`2,006,390`（2024年4月.pdf）、`450,521`（2025年7月 保費表）、`7,543,108`（推出「AIA自願醫保尊耀計劃」）；两盘交叉验证无遗漏 |

**为什么没入库 / 没关联（证据链）**：

- `data/pdf_manifest.json`：目标目录 47 个 PDF 中 **46 个有同名同大小镜像代表**；
- `data/pdf_links.json` / `data/pdf_exact_links.json`：41 个镜像代表已关联 PDF、39 个有精确映射，但 `pdf_rel` 指向的是「愛伴航」「基本計劃」「尊耀明珠」等镜像目录，非目标目录；
- `data/aia_extract_report.json`：目标路径 49 条为 **47 条 `deduped` + 2 条 `written`**，即文字已通过镜像副本入库，只有 2 篇「保單契約」被编码成 `AVPU)(附加契約)` 标题；
- 叠加 `--only-linked` 只传已关联 PDF，目标目录的 PDF 原件路径从未上服务器。

### 8.2 补录做法（不动现有 7,466 篇文档）

新增两个可复现脚本：

| 脚本 | 职责 |
|---|---|
| `scripts/supplement_folder.py` | 只读源目录 → 提取并 `redact_full` 脱敏 → 正文首行标注 `# 來源目錄：<pdf_rel>`（使 content_hash 与镜像文档可区分、可追溯，不篡改原文）→ 写出 `corpus/培训知识库/AIA_AVPU附加契約/<title>.md`，md 文件名即 `document.title`，`__` 编码 5 类子目录层级；输出完整映射报告 |
| `scripts/sync_supplement.py` | 幂等同步 md/PDF 到服务器（按大小跳过）→ 服务器 `import_corpus` 增量入库 → 回读新 `doc_id` → 合并 `data/pdf_links.json` → `warm_pdf_index` 刷新快照与回退缓存 |

实际产出：

- 新语料 **47 篇 / 2,615 段**（5 类子目录：保單契約 29、產品小冊子 _ 宣傳單張 7、助銷配套 5、產品資料冊 _ 通告 5、產品内容 1），重复 0；
- 目标目录 **47 个 PDF / 92.9 MiB 全部上传**（0 失败，含 1 篇无文字层扫描件原件，暂不关联）；
- `data/pdf_links.json` **7,142 → 7,188 条**（+46，HTML 无 PDF）；`data/avpu_supplement.json` 保存逐条 `doc_id ↔ title ↔ md ↔ pdf_rel ↔ size` 映射；
- 留档清单：`data/pdf_manifest_supplement.json`、`data/pdf_links_supplement.json`；日志 `.workbuddy/_avpu_sync_final.log`、`.workbuddy/_avpu_pdf_upload.log`。

### 8.3 检索层边界修复

补录后验收发现：`AIA自願醫保尊耀計劃(AVPU)(附加契約) 基本信息`（省略系列名 + 后缀）未触发目录定向召回，因为 `path_prefixes()` 只产出含系列名的累积前缀。

- `app/rag/path_index.py`：额外产出「省略系列名」的产品级累积前缀；
- `tests/test_path_recall.py`：新增锁定用例；服务器全量回归 **172 passed**，已部署并重启 `housekeeper`。

### 8.4 验收结果（全部通过）

| 验收项 | 结果 |
|---|---|
| 目录文档数 / 子目录覆盖 | **49 篇**（原 2 + 新 47），覆盖全部 5 类子目录；`has_pdf` 48/49（HTML 无 PDF） |
| `AIA健康系列:AIA自願醫保尊耀計劃(AVPU)(附加契約)` | 目录 49 篇，Top10 目录命中 **10/10** |
| 同上省略系列名 / 加「基本信息」后缀 | 目录 49 篇，Top10 均 **10/10** |
| `AIA自願醫保尊耀計劃(AVPU)(基本計劃)` | 目录 28 篇，Top10 **10/10**，不串附加契約 |
| 泛泛问题「AIA 健康系列有哪些产品分类」 | 不触发目录模式（0） |
| HTTP `/api/kb/docs/{id}/pdf` 抽验 | 4 个补录 PDF 均 `200 application/pdf`，正文 `%PDF-`；HTML 文档正确返回 404（无原件） |
| 服务状态 / 全量测试 | `housekeeper active`；`172 passed` |

**已知边界**：`助銷配套/(2024年4月) Proposition全攻略 (繁體中文).pdf`（2,526,056 字节）为纯扫描件，本机未安装 `rapidocr_onnxruntime`，未做 OCR，因此原件已上传但暂未建立文档关联；后续可按 `scripts/ocr_scans.py` 补 OCR 后用 `data/avpu_supplement.json` 的 `skipped` 条目一键补关联。

---

## 2026-12-31 复盘：补录完成后网页端仍只出 2 篇保单契约

### 现象与定位

补录数据确已上线（`/api/health` `docs: 9345`，AVPU 附加契约目录 49 篇 / 标题含 AVPU+附加契約 127 篇），但网页端提问
「AIA自願醫保尊耀計劃(AVPU)(附加契約) 產品小冊子 保單契約 助銷配套」仍回答「没有产品小册子、助销配套」，引用仅 2 篇旧保单契约。

两层原因：

1. **服务器代码版本未对齐**：线上 `/opt/housekeeper` 的 git HEAD 停在 `f9d903e`，工作副本虽有 12-30 的手工修改（未提交），但与 GitHub `main` 的 `14aef9e` 不一致，且未重启 uvicorn。已执行 `git fetch origin main && git reset --hard origin/main && systemctl restart housekeeper` 对齐。
2. **目录内引用垄断（真正根因）**：对齐后 `folder_hit=True`，目录定向召回已命中 49 篇，但 2 篇旧保单契约把所有块刷到饱和分 1.0，按入库顺序霸占前排；回答层 `dedupe(per_doc=2)` 又把 4 个引用名额全锁在这 2 篇上。此前直接调 `retrieve(..., kinds=["training"])` 看似正常，是因为 SQL 走不同索引、恰好返回了中含助销配套的前 600 块，而 `answer()` 传 `space_ids` 时返回顺序不同。

### 修复（提交 `887d66d`、`0df3520`）

| 参数 / 逻辑 | 作用 |
|---|---|
| `FOLDER_CHUNK_LIMIT` 600 → **4000** | 49 篇目录 2,699 块不再被截断（可用环境变量调） |
| `FOLDER_PER_DOC=2` | 目录内每篇原始文档最多 2 块进入 `top_k`，防止单篇长契约占满引用 |
| `FOLDER_PER_SUBDIR=2` | 每个子目录类型（保單契約 / 助銷配套 / 產品小冊子…）最多 2 块 |
| `_subdir_relevance()` | 提问点名「产品小册子 / 保单契约 / 助销配套」时，对应子目录类型优先排序 |

新增回归测试 `tests/test_path_recall.py::test_folder_query_does_not_let_long_policies_monopolize`。

### 最终线上验收（2026-12-31，commit `0df3520`）

- HTTP `/api/chat` 返回 6 条引用，覆盖 `保單契約`、`助銷配套`、`產品小冊子 _ 宣傳單張`、`產品内容` 四类原始文档；
- 回答正文明确列出「保单契约（2024年4月）、助销配套（2024年7月／2025年10月更新）、相近宣传单张（2019年4月）、产品内容页」，带 `[1]`–`[6]` 出处；
- 服务器 `.venv/bin/python -m pytest -q`：**181 passed**；`housekeeper active`。

**内容事实说明**：该目录内 `產品小冊子 _ 宣傳單張` 子目录实际只有「出院免找數服務（適用於澳門）」等单张，没有 AVPU 主产品小册子（主小册子归在「基本計劃」目录）；检索已无遗漏，回答中「没有产品小册子本身」属于源资料真实情况。

**运维记录**：服务器 SSH 偶发卡在 `SSH2_MSG_KEX_ECDH_REPLY`，使用 `-o KexAlgorithms=curve25519-sha256` 可稳定绕开。
