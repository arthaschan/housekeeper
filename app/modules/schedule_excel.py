"""日程 Excel 解析与模板生成（共享日程由管理员导入，个人日程由成员本人导入）。

表格约定（第一行表头，列顺序不限，列名可用常见别名）：
    标题 | 开始时间 | 结束时间 | 全天 | 类型 | 地点 | 备注

- 时间支持 Excel 日期单元格、`2026-12-21 09:30`、`2026/12/21 09:30` 等文本格式；
  只填日期不填时间按「全天」处理；结束时间留空时，定时日程默认 +1 小时，全天默认 +1 天。
- 逐行校验：有问题的行不会中断整份导入，会被跳过并带回 Excel 行号和原因。
- 只接受 .xlsx（旧版 .xls 请先在 Excel 里另存为 .xlsx）。
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta
from io import BytesIO

XLSX_MIME = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_IMPORT_BYTES = 5 * 1024 * 1024
MAX_IMPORT_ROWS = 2000

HEADERS = ["标题", "开始时间", "结束时间", "全天", "类型", "地点", "备注"]

_ALIASES: dict[str, tuple[str, ...]] = {
    "title": ("标题", "主题", "日程", "日程标题", "事项", "名称", "title"),
    "starts_at": ("开始时间", "开始", "起始时间", "start", "start_at", "starts_at"),
    "ends_at": ("结束时间", "结束", "截止时间", "end", "end_at", "ends_at"),
    "all_day": ("全天", "全天事件", "all_day", "allday"),
    "category": ("类型", "分类", "类别", "category"),
    "location": ("地点", "地址", "location", "会议室"),
    "note": ("备注", "说明", "描述", "note", "notes"),
}

CATEGORY_ALIASES = {
    "work": "work", "工作": "work",
    "meeting": "meeting", "会议": "meeting",
    "training": "training", "培训": "training",
    "client": "client", "客户": "client", "拜访": "client", "面谈": "client",
    "personal": "personal", "私人": "personal", "个人": "personal",
}

_DT_FORMATS = (
    "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%dT%H:%M",
    "%Y/%m/%d %H:%M:%S", "%Y/%m/%d %H:%M",
    "%Y.%m.%d %H:%M", "%Y年%m月%d日 %H:%M", "%Y年%m月%d日%H:%M",
    "%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d", "%Y年%m月%d日",
)
_EXCEL_EPOCH = datetime(1899, 12, 30)


def _norm_header(v) -> str:
    return "".join(str(v or "").split()).strip().lower()


_HEADER_LOOKUP: dict[str, str] = {}
for _field, _names in _ALIASES.items():
    for _n in _names:
        _HEADER_LOOKUP[_norm_header(_n)] = _field


def _map_header(row) -> dict[int, str]:
    found: dict[int, str] = {}
    for idx, cell in enumerate(row or ()):
        key = _HEADER_LOOKUP.get(_norm_header(cell))
        if key and key not in found.values():
            found[idx] = key
    return found


def _text(v) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def _parse_dt(v) -> tuple[datetime, bool] | None:
    """返回 (时间, 是否仅日期)。无法识别返回 None。"""
    if v is None or (isinstance(v, str) and not v.strip()):
        return None
    if isinstance(v, datetime):
        return v.replace(microsecond=0, tzinfo=None), False
    if isinstance(v, date):
        return datetime.combine(v, time(0, 0)), True
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        if v <= 0:
            return None
        # Excel 序列日期（1900 日期系统）；20000 约等于 1954 年，避免把普通数字误当日期
        if v >= 20000:
            return (_EXCEL_EPOCH + timedelta(days=float(v))).replace(microsecond=0), False
        return None
    s = str(v).strip()
    for fmt in _DT_FORMATS:
        try:
            dt = datetime.strptime(s, fmt)
        except ValueError:
            continue
        return dt, ("%" in fmt and not any(ch in fmt for ch in ("%H", "%M", "%S")))
    return None


def _parse_all_day(v) -> bool | None:
    s = _norm_header(v)
    if not s:
        return None
    if s in ("1", "true", "yes", "y", "是", "全天", "√"):
        return True
    if s in ("0", "false", "no", "n", "否", ""):
        return False
    return None


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%S")


def parse_workbook(data: bytes) -> dict:
    """解析上传的 .xlsx：返回 {rows, skipped, total}。"""
    if not data:
        raise ValueError("文件是空的")
    if len(data) > MAX_IMPORT_BYTES:
        raise ValueError("文件超过 5MB，请拆分后再导入")
    if data[:8] == b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1":
        raise ValueError("这是旧版 .xls 文件，请在 Excel 中「另存为 .xlsx」后再导入")
    try:
        from openpyxl import load_workbook
    except ImportError as e:  # pragma: no cover - 部署缺依赖时给出可定位提示
        raise ValueError("服务器缺少 openpyxl 依赖，无法解析 Excel") from e
    try:
        wb = load_workbook(BytesIO(data), read_only=True, data_only=True)
    except Exception as e:  # noqa: BLE001 - openpyxl 对坏文件抛多种异常
        raise ValueError("无法读取该 Excel，请确认是 .xlsx 且文件未损坏") from e

    try:
        ws = wb.worksheets[0]
        it = ws.iter_rows(values_only=True)
        header_map: dict[int, str] = {}
        header_row_no = 0
        # 容忍前 5 行里有标题/说明行，找到含「标题」和「开始时间」的那一行当表头
        for i in range(1, 6):
            try:
                row = next(it)
            except StopIteration:
                break
            hm = _map_header(row)
            if "title" in hm.values() and "starts_at" in hm.values():
                header_map, header_row_no = hm, i
                break
        if not header_map:
            raise ValueError("表头缺少必要列：至少要有「标题」和「开始时间」（建议直接下载模板填写）")

        col = {field: idx for idx, field in header_map.items()}
        rows: list[dict] = []
        skipped: list[dict] = []
        total = 0
        row_no = header_row_no
        for raw in it:
            row_no += 1
            if raw is None or all((c is None or (isinstance(c, str) and not c.strip())) for c in raw):
                continue
            total += 1
            if total > MAX_IMPORT_ROWS:
                raise ValueError(f"单次最多导入 {MAX_IMPORT_ROWS} 行，请拆分文件后分批导入")

            def cell(field: str):
                idx = col.get(field)
                if idx is None or idx >= len(raw):
                    return None
                return raw[idx]

            title = _text(cell("title"))
            if not title:
                skipped.append({"row": row_no, "reason": "标题为空"})
                continue

            start_parsed = _parse_dt(cell("starts_at"))
            if not start_parsed:
                skipped.append({"row": row_no, "reason": "开始时间无法识别（示例：2026-12-21 09:30）"})
                continue
            start, date_only = start_parsed

            end_raw = cell("ends_at")
            end_parsed = _parse_dt(end_raw) if end_raw not in (None, "") else None
            if end_raw not in (None, "") and not end_parsed:
                skipped.append({"row": row_no, "reason": "结束时间无法识别（示例：2026-12-21 11:00）"})
                continue

            all_day_raw = _parse_all_day(cell("all_day"))
            if all_day_raw is None:
                skipped.append({"row": row_no, "reason": "「全天」只能填 是 / 否"})
                continue
            all_day = bool(all_day_raw) or date_only

            if end_parsed:
                end, _ = end_parsed
            else:
                end = start + (timedelta(days=1) if all_day else timedelta(hours=1))
            if end <= start:
                skipped.append({"row": row_no, "reason": "结束时间必须晚于开始时间"})
                continue

            cat_raw = _text(cell("category"))
            category = CATEGORY_ALIASES.get(cat_raw.lower(), CATEGORY_ALIASES.get(cat_raw, "work"))

            rows.append({
                "row": row_no,
                "title": title,
                "starts_at": _iso(start),
                "ends_at": _iso(end),
                "all_day": 1 if all_day else 0,
                "category": category,
                "location": _text(cell("location")),
                "note": _text(cell("note")),
            })
        return {"rows": rows, "skipped": skipped, "total": total}
    finally:
        wb.close()


def build_template(scope: str = "shared") -> bytes:
    """生成导入模板：第一个表是空白填写区 + 两条示例，第二个表是填写说明。

    scope='shared' 供管理员在后台导入共享日程；scope='personal' 供成员导入仅自己可见的个人日程。
    """
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    personal = scope == "personal"
    sheet_name = "个人日程" if personal else "共享日程"
    wb = Workbook()
    ws = wb.active
    ws.title = sheet_name
    ws.append(HEADERS)
    head_fill = PatternFill("solid", fgColor="D31145")
    for idx in range(1, len(HEADERS) + 1):
        c = ws.cell(row=1, column=idx)
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = head_fill
        c.alignment = Alignment(horizontal="center", vertical="center")
    ws.append(["区域周会 · 上周数据与本周动作", "2026-12-21 09:30", "2026-12-21 11:00", "否", "会议", "会议室 A", "全体成员参加"])
    ws.append(["公司开放日", "2026-12-26", "", "是", "工作", "中环办公室", "全天示例：结束时间可留空"])
    for i, w in enumerate([34, 20, 20, 8, 10, 18, 32], start=1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = "A2"

    info = wb.create_sheet("填写说明")
    scope_line = (
        "7. 导入后仅你自己可见，可随时在「日程任务」修改或删除；共享日程由管理员在「管理后台 → 共享日程」导入。"
        if personal
        else "7. 导入后全体成员可见，成员只能查看；修改或删除请回到「管理后台 → 共享日程」。"
    )
    lines = [
        [("个人日程" if personal else "共享日程") + "导入说明"],
        [f"1. 在「{sheet_name}」表里填写，第一行表头不要改；示例两行可直接删除或覆盖。"],
        ["2. 必填：标题、开始时间；其余列可留空。"],
        ["3. 时间示例：2026-12-21 09:30（也支持 2026/12/21 09:30、Excel 日期单元格）。只填日期按全天处理。"],
        ["4. 结束时间留空：定时日程默认 +1 小时，全天默认 +1 天；填了则必须晚于开始时间。"],
        ["5. 全天：填 是 / 否。"],
        ["6. 类型可填：工作 / 会议 / 培训 / 客户 / 私人（留空按「工作」）。"],
        [scope_line],
        ["8. 单次最多 2000 行、文件不超过 5MB；只支持 .xlsx，.xls 请先另存为 .xlsx。"],
        ["9. 有问题的行会被跳过并在导入结果里列出行号和原因，不影响其他行入库。"],
    ]
    for line in lines:
        info.append(line)
    info["A1"].font = Font(bold=True, size=13, color="D31145")
    info.column_dimensions["A"].width = 96
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue()
