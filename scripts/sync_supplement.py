"""把 supplement_folder.py 的补录结果同步到服务器并刷新 PDF 关联。

流程（幂等，按远端文件大小跳过已传文件）：
1. 上传脱敏 md 到服务器 `corpus/培训知识库/<category>/`；
2. 上传原始 PDF 到服务器 `corpus/原始PDF/<pdf_rel>`；
3. 服务器执行 `scripts.import_corpus` 增量入库（不动历史文档与标题）；
4. 按标题从服务器数据库取回新 doc_id，写入补录报告；
5. 合并 `data/pdf_links.json`（服务器与本地各备份一份后更新）；
6. 服务器执行 `scripts.warm_pdf_index` 刷新 PDF 快照与回退缓存。

凭证只从环境变量 HK_PASS 读取，不落在代码或仓库里。

用法::

    HK_PASS='...' python -m scripts.sync_supplement \
        --host <服务器IP> --report data/avpu_supplement.json
"""
from __future__ import annotations

import argparse
import json
import os
import posixpath
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import paramiko

ROOT = Path(__file__).resolve().parents[1]
REMOTE_BASE = "/opt/housekeeper"


def connect(host: str, user: str, password: str):
    c = paramiko.SSHClient()
    c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    c.connect(host, username=user, password=password, timeout=30,
              allow_agent=False, look_for_keys=False)
    return c, c.open_sftp()


_mkdir_lock = threading.Lock()


def _exists(sftp, path: str) -> bool:
    try:
        sftp.stat(path)
        return True
    except OSError:
        return False


def mkdirs(sftp, remote_dir: str) -> None:
    with _mkdir_lock:
        cur = ""
        for seg in remote_dir.strip("/").split("/"):
            if not seg:
                continue
            cur += "/" + seg
            if _exists(sftp, cur):
                continue
            try:
                sftp.mkdir(cur)
            except OSError:
                if not _exists(sftp, cur):
                    raise


def remote_size(sftp, remote: str) -> int:
    try:
        return sftp.stat(remote).st_size
    except IOError:
        return -1


def run(ssh, cmd: str, timeout: float = 900) -> str:
    _, out, err = ssh.exec_command(cmd, timeout=timeout)
    rc = out.channel.recv_exit_status()
    so = out.read().decode("utf-8", "replace")
    se = err.read().decode("utf-8", "replace")
    if rc != 0:
        raise RuntimeError(f"远端命令失败（{rc}）：{cmd}\nSTDOUT: {so}\nSTDERR: {se}")
    return so


def upload_batch(host: str, user: str, password: str, jobs: list[tuple[Path, str]],
                 workers: int, label: str, rounds: int = 4) -> None:
    if not jobs:
        print(f"[sync] {label}：无待传文件", flush=True)
        return
    todo = []
    c0, s0 = connect(host, user, password)
    try:
        for local, remote in jobs:
            if not local.is_file():
                raise FileNotFoundError(local)
            if remote_size(s0, remote) == local.stat().st_size:
                continue
            todo.append((local, remote))
    finally:
        s0.close()
        c0.close()
    print(f"[sync] {label}：{len(jobs)} 个，待传 {len(todo)} 个", flush=True)
    if not todo:
        return
    t0 = time.time()
    done = 0

    for rnd in range(1, rounds + 1):
        if not todo:
            break
        nw = min(workers, len(todo))
        conns: list = []
        try:
            conns = [connect(host, user, password) for _ in range(nw)]

            def one(conn_pair, job):
                _, sftp = conn_pair
                local, remote = job
                mkdirs(sftp, posixpath.dirname(remote))
                # 每线程单独打开远端文件，写入失败后由外层重连重试
                sftp.put(str(local), remote)
                if remote_size(sftp, remote) != local.stat().st_size:
                    raise RuntimeError(f"校验失败：{remote}")
                return job

            with ThreadPoolExecutor(max_workers=nw) as pool:
                futs = [pool.submit(one, conns[i % nw], j) for i, j in enumerate(todo)]
                failed = []
                for f in as_completed(futs):
                    try:
                        f.result()
                        done += 1
                        if done % 10 == 0 or done == len(jobs):
                            print(f"[sync] {label} {done}/{len(jobs)} | {time.time()-t0:.0f}s", flush=True)
                    except Exception as e:  # noqa: BLE001
                        failed.append(e)
                if failed:
                    print(f"[sync] {label} 第 {rnd} 轮失败 {len(failed)} 个：{str(failed[0])[:120]}", flush=True)
        finally:
            for c, s in conns:
                try:
                    s.close()
                    c.close()
                except Exception:  # noqa: BLE001
                    pass
        # 以远端实际大小为准重建待传清单（成功的不重传）
        c1, s1 = connect(host, user, password)
        try:
            todo = [j for j in todo if remote_size(s1, j[1]) != j[0].stat().st_size]
        finally:
            s1.close()
            c1.close()
    if todo:
        raise RuntimeError(f"{label} 仍有 {len(todo)} 个文件未成功上传")


def upload_md_archive(host: str, user: str, password: str,
                      md_jobs: list[tuple[Path, str]]) -> None:
    """把大量小 md 打成一个 tar.gz 一次上传并远端解压（避免逐文件 SFTP 的 RTT 开销）。"""
    if not md_jobs:
        print("[sync] md：无待传文件", flush=True)
        return
    dest = posixpath.dirname(md_jobs[0][1])
    with tempfile.TemporaryDirectory() as td:
        archive = Path(td) / "batch_md.tgz"
        with tarfile.open(archive, "w:gz") as tf:
            for local, _ in md_jobs:
                tf.add(local, arcname=local.name)
        remote_tmp = "/tmp/_housekeeper_batch_md.tgz"
        c, sftp = connect(host, user, password)
        try:
            mkdirs(sftp, dest)
            sftp.put(str(archive), remote_tmp)
            run(c, f"tar -xzf {remote_tmp} -C {dest} && rm -f {remote_tmp}", timeout=600)
        finally:
            sftp.close()
            c.close()
    print(f"[sync] md 打包上传 {len(md_jobs)} 个 → {dest}", flush=True)


_READBACK_SCRIPT = """\
import json, sqlite3
titles = json.load(open('/tmp/_hk_titles.json', encoding='utf-8'))
db = sqlite3.connect('/opt/housekeeper/data/workstation.db')
by = {t: i for i, t in db.execute('SELECT id, title FROM document')}
print(json.dumps({t: by[t] for t in titles if t in by}, ensure_ascii=False))
"""


def read_doc_ids(ssh, sftp, titles: list[str]) -> dict[str, str]:
    """按标题回读 doc_id。

    标题清单走 SFTP 临时文件而不是拼进 `python -c` 命令行：补录上千篇时
    命令行会超过 180KB，远端 sshd 通道直接卡死（无输出、不退出）。
    """
    with tempfile.TemporaryDirectory() as td:
        tp = Path(td) / "titles.json"
        sp = Path(td) / "readback.py"
        tp.write_text(json.dumps(titles, ensure_ascii=False), encoding="utf-8")
        sp.write_text(_READBACK_SCRIPT, encoding="utf-8")
        sftp.put(str(tp), "/tmp/_hk_titles.json")
        sftp.put(str(sp), "/tmp/_hk_readback.py")
    raw = run(ssh, f"cd {REMOTE_BASE} && .venv/bin/python /tmp/_hk_readback.py").strip()
    return json.loads(raw)


def main() -> int:
    ap = argparse.ArgumentParser(description="同步补录 md/PDF 到服务器并更新 PDF 关联")
    ap.add_argument("--host", default=os.environ.get("HK_HOST", ""))
    ap.add_argument("--user", default=os.environ.get("HK_USER", "root"))
    ap.add_argument("--report", default="data/avpu_supplement.json")
    ap.add_argument("--workers", type=int, default=4)
    ap.add_argument("--steps", default="md,pdf,import,links,warm",
                    help="逗号分隔：md,pdf,import,links,warm")
    args = ap.parse_args()
    if not args.host or "HK_PASS" not in os.environ:
        ap.error("需要 --host 与环境变量 HK_PASS")
    password = os.environ["HK_PASS"]
    steps = {x.strip() for x in args.steps.split(",") if x.strip()}
    rp = Path(args.report)
    rep = json.loads(rp.read_text(encoding="utf-8"))
    docs = rep["docs"]
    cat = rep["category"]

    md_jobs = [(ROOT / d["md_rel"], f"{REMOTE_BASE}/corpus/培训知识库/{cat}/{Path(d['md_rel']).name}")
               for d in docs]
    # 无文字层的扫描件也把原件传上去（暂不建文档/不关联，留待补 OCR 后一键关联）
    pdf_entries = [(d, d["src_rel"], d["pdf_rel"]) for d in docs if d["source"] == "pdf"] + [
        (x, x["src_rel"], x["pdf_rel"]) for x in rep.get("skipped", [])
        if x["pdf_rel"].lower().endswith(".pdf")
    ]
    pdf_jobs = [(Path(item.get("src_abs") or (Path(rep["src"]) / src_rel)),
                 f"{REMOTE_BASE}/corpus/原始PDF/{pdf_rel}")
                for item, src_rel, pdf_rel in pdf_entries]

    if "md" in steps:
        upload_md_archive(args.host, args.user, password, md_jobs)
    if "pdf" in steps:
        # 复用已验证的分块流水线上传器（8 并发、断点跳过、网络盘自动重连）
        pdf_prefix = f"{REMOTE_BASE}/corpus/原始PDF/"
        items = [{
            "rel": remote.replace(pdf_prefix, "", 1),
            "size": local.stat().st_size,
            "md5": "",
            "root": remote.replace(pdf_prefix, "", 1).split("/", 1)[0],
        } for local, remote in pdf_jobs]
        mpath = ROOT / "data" / "_batch_pdf_manifest.json"
        lpath = ROOT / "data" / "_batch_pdf_links.json"
        mpath.write_text(json.dumps({"items": items}, ensure_ascii=False), encoding="utf-8")
        lpath.write_text(json.dumps({f"k{i}": it["rel"] for i, it in enumerate(items)},
                                    ensure_ascii=False), encoding="utf-8")
        env = dict(os.environ, HK_PASS=password)
        subprocess.run([
            sys.executable, "-m", "scripts.upload_pdfs",
            "--host", args.host, "--user", args.user, "--only-linked",
            "--manifest", str(mpath), "--links", str(lpath),
            "--workers", str(args.workers),
            "--failed-log", "data/_batch_pdf_failed.json",
        ], cwd=str(ROOT), env=env, check=True)

    c, sftp = connect(args.host, args.user, password)
    try:
        if "import" in steps:
            print("[sync] 服务器增量入库…", flush=True)
            print(run(c, f'cd {REMOTE_BASE} && .venv/bin/python -m scripts.import_corpus '
                         f'--kind training --dir "corpus/培训知识库/{cat}"'), flush=True)

        # 无论是否执行 import，都按标题回读 doc_id（便于分步重试）
        by_title = read_doc_ids(c, sftp, [d["title"] for d in docs])
        for d in docs:
            d["doc_id"] = by_title.get(d["title"], "")
        rp.write_text(json.dumps(rep, ensure_ascii=False, indent=1), encoding="utf-8")
        missing = [d["title"] for d in docs if not d["doc_id"]]
        print(f"[sync] 文档 ID 匹配 {len(docs)-len(missing)}/{len(docs)}", flush=True)
        if missing:
            print("  未匹配示例：" + " | ".join(missing[:3]), flush=True)

        if "links" in steps:
            remote_links = f"{REMOTE_BASE}/data/pdf_links.json"
            local_links = ROOT / "data/pdf_links.json"
            cur_links = json.loads(sftp.file(remote_links, "r").read().decode("utf-8"))
            before = len(cur_links)
            for d in docs:
                if d["doc_id"] and d["source"] == "pdf":
                    cur_links[d["doc_id"]] = d["pdf_rel"]
            merged = json.dumps(cur_links, ensure_ascii=False, indent=1)
            if before != len(cur_links):
                try:
                    sftp.stat(remote_links + ".pre_supplement")
                except IOError:
                    sftp.rename(remote_links, remote_links + ".pre_supplement")
                with sftp.file(remote_links, "w") as f:
                    f.write(merged)
                local_links.write_text(merged, encoding="utf-8")
            print(f"[sync] pdf_links.json {before} → {len(cur_links)} 条", flush=True)

        if "warm" in steps:
            print("[sync] 刷新服务器 PDF 索引…", flush=True)
            print(run(c, f"cd {REMOTE_BASE} && .venv/bin/python -m scripts.warm_pdf_index"), flush=True)
    finally:
        sftp.close()
        c.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
