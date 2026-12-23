"""预热原始 PDF 的「标题回退匹配」缓存（data/pdf_fallback.json）。

列表接口不再为 7000+ 篇资料逐篇做模糊匹配；这份缓存提前把每篇资料
（能通过 pdf_links.json 关联的除外）的匹配结果算好落盘，部署后首次打开
知识库、或首次点开 PDF 时就不用再等待。

用法（在服务器项目目录下执行，不会改数据库/文件）::

    .venv/bin/python -m scripts.warm_pdf_index
"""
from __future__ import annotations

import time

from app.db import q
from app.modules import pdf_link


def main() -> None:
    t0 = time.time()
    idx = pdf_link._INDEX
    idx._refresh()  # 强制重建目录快照
    docs = q("SELECT id, title FROM document WHERE status != 'archived'")
    linked = cached = matched = missed = 0
    for i, d in enumerate(docs, 1):
        did, title = d["id"], d.get("title") or ""
        hit = idx.path_for(did, title, resolve=True)
        if did in idx._snap.ok_links:
            linked += 1
        elif hit is not None:
            matched += 1
        else:
            missed += 1
        if i % 1000 == 0:
            print(f"[warm] {i}/{len(docs)} …", flush=True)
    idx.save_fallback()
    with idx._lock:
        cached = len(idx._fallback)
    print(
        f"[warm] 资料 {len(docs)} 篇：pdf_links 已关联 {linked}，回退匹配命中 {matched}，"
        f"未找到原件 {missed}；回退缓存共 {cached} 条，耗时 {time.time() - t0:.2f}s",
        flush=True,
    )


if __name__ == "__main__":
    main()
