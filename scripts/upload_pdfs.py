"""并发上传原始 PDF 到服务器，支持网络盘掉线自动等待重连与断点续传。

凭证只从环境变量 HK_PASS 读取，不落在代码或仓库里。

示例::

    HK_PASS='...' python -m scripts.upload_pdfs \
        --host your-server-ip \
        --root 微盘资料=D:/微盘资料 \
        --root aia="F:/2024.02.21数据中心案例&词汇/aia" \
        --only-linked --wait-drive 7200
"""
from __future__ import annotations

import argparse
import json
import os
import queue
import sys
import threading
import time
from pathlib import Path

import paramiko

DEFAULT_REMOTE_ROOT = "/opt/housekeeper/corpus/原始PDF"


def connect(host: str, user: str, password: str, timeout: int = 30):
    c = paramiko.SSHClient()
    c.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    c.connect(host, username=user, password=password, timeout=timeout,
              allow_agent=False, look_for_keys=False)
    return c, c.open_sftp()


def remote_sizes(c: paramiko.SSHClient, remote_root: str) -> dict[str, int]:
    _, out, _ = c.exec_command(
        f'find "{remote_root}" -type f -printf "%p %s\\n" 2>/dev/null', timeout=180
    )
    res: dict[str, int] = {}
    for line in out.read().decode("utf-8", "replace").splitlines():
        parts = line.rsplit(" ", 1)
        if len(parts) == 2:
            try:
                res[parts[0]] = int(parts[1])
            except ValueError:
                pass
    return res


def drive_ok(root: Path) -> bool:
    """判断网络盘是否真的可用（目录缓存存在但断开时会失败）。"""
    try:
        if not root.is_dir():
            return False
        with os.scandir(root) as it:
            next(it, None)
        return True
    except OSError:
        return False


def wait_for_drive(roots: list[Path], interval: float, timeout: float,
                   log) -> bool:
    """等待掉线的网络盘恢复；timeout<=0 表示无限等待。"""
    t0 = time.time()
    n = 0
    while True:
        bad = [r for r in roots if not drive_ok(r)]
        if not bad:
            return True
        if timeout > 0 and time.time() - t0 >= timeout:
            log(f"[upload] 等待网络盘恢复超时（{timeout:.0f}s）：{[str(r) for r in bad]}")
            return False
        n += 1
        if n == 1 or n % 6 == 0:
            log(f"[upload] 网络盘不可用，等待自动重连… "
                f"{[str(r) for r in bad]}（{time.time()-t0:.0f}s）")
        time.sleep(interval)


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--host", default=os.environ.get("HK_HOST", ""), help="服务器地址，或环境变量 HK_HOST")
    ap.add_argument("--user", default=os.environ.get("HK_USER", "root"))
    ap.add_argument("--remote-root", default=DEFAULT_REMOTE_ROOT)
    ap.add_argument("--root", action="append", default=[], metavar="NAME=PATH",
                    help="本地源根目录映射，可重复；默认按 manifest 根目录名推断")
    ap.add_argument("--manifest", default="data/pdf_manifest.json")
    ap.add_argument("--links", default="data/pdf_links.json")
    ap.add_argument("--only-linked", action="store_true", help="只传被 pdf_links.json 引用的 PDF")
    ap.add_argument("--only-root", default="", help="只传指定根名（如 aia）")
    ap.add_argument("--limit", type=int, default=0, help="按体积升序只取前 N 个")
    ap.add_argument("--max-new", type=int, default=0, help="本次最多新传 N 个")
    ap.add_argument("--workers", type=int, default=8)
    ap.add_argument("--wait-drive", type=float, default=7200,
                    help="网络盘掉线时最长等待秒数（默认 7200，0 表示无限等待）")
    ap.add_argument("--probe-interval", type=float, default=10.0, help="网络盘探测间隔秒数")
    ap.add_argument("--max-read-retries", type=int, default=20,
                    help="单个文件连续读失败超过此次数才判失败（配合自动重连）")
    ap.add_argument("--failed-log", default="data/pdf_upload_failed.json")
    args = ap.parse_args(argv)
    if not args.host:
        ap.error("缺少 --host 或环境变量 HK_HOST")
    if "HK_PASS" not in os.environ:
        ap.error("缺少环境变量 HK_PASS")
    return args


def log(msg: str) -> None:
    print(msg, flush=True)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    password = os.environ["HK_PASS"]

    roots: dict[str, Path] = {}
    for item in args.root:
        name, _, path = item.partition("=")
        roots[name.strip()] = Path(path.strip())
    defaults = {
        "微盘资料": Path(r"D:\微盘资料"),
        "aia": Path(r"F:\2024.02.21数据中心案例&词汇\aia"),
    }
    for name, path in defaults.items():
        roots.setdefault(name, path)

    manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"))
    items = manifest["items"]
    if args.only_linked and Path(args.links).exists():
        linked = set(json.loads(Path(args.links).read_text(encoding="utf-8")).values())
        items = [x for x in items if x["rel"] in linked]
    if args.only_root:
        items = [x for x in items if x["rel"].startswith(args.only_root + "/")]
    items.sort(key=lambda x: (x["size"], x["rel"]))
    if args.limit:
        items = items[:args.limit]

    # 启动前先等所需网络盘就绪，避免把整个盘误判为「本地缺失」
    needed_roots = sorted({it["rel"].split("/", 1)[0] for it in items})
    if not wait_for_drive([roots[r] for r in needed_roots if r in roots],
                          args.probe_interval, args.wait_drive, log):
        return 3

    jobs: list[tuple[Path, str, int]] = []
    missing = 0
    for it in items:
        root_name, sub = it["rel"].split("/", 1)
        if root_name not in roots:
            missing += 1
            continue
        local = roots[root_name] / sub
        if not local.is_file():
            missing += 1
            continue
        jobs.append((local, f"{args.remote_root}/{it['rel']}", it["size"]))
    log(f"[upload] 任务 {len(jobs)} 个 / {sum(j[2] for j in jobs)/1024**3:.2f} GiB；本地缺失 {missing}")

    if not wait_for_drive([roots[r] for r in needed_roots if r in roots],
                          args.probe_interval, args.wait_drive, log):
        return 3

    c0, _ = connect(args.host, args.user, password)
    existing = remote_sizes(c0, args.remote_root)
    c0.close()
    todo = [j for j in jobs if existing.get(j[1]) != j[2]]
    skipped = len(jobs) - len(todo)
    if args.max_new:
        todo = todo[:args.max_new]
    log(f"[upload] 已完成跳过 {skipped}，本次待传 {len(todo)}")
    if not todo:
        return 0

    q: queue.Queue = queue.Queue()
    for j in todo:
        q.put(j)
    total_bytes = sum(j[2] for j in todo)
    lock = threading.Lock()
    drive_down = threading.Event()
    give_up = threading.Event()
    state = {"done": 0, "bytes": 0, "failed": [], "t0": time.time(),
             "read_err": {}, "reconnects": 0}

    def watcher() -> None:
        while not give_up.is_set():
            if not drive_down.is_set():
                time.sleep(1)
                continue
            ok = wait_for_drive([roots[r] for r in needed_roots if r in roots],
                                args.probe_interval, args.wait_drive, log)
            if ok:
                log("[upload] 网络盘已恢复，继续续传")
                drive_down.clear()
            else:
                give_up.set()
                break

    threading.Thread(target=watcher, daemon=True).start()

    def worker() -> int:
        c, sftp = None, None

        def ensure_conn():
            nonlocal c, sftp
            if c is None:
                c, sftp = connect(args.host, args.user, password)
                return
            try:
                sftp.stat("/")
            except Exception:
                try:
                    sftp.close()
                except Exception:
                    pass
                try:
                    c.close()
                except Exception:
                    pass
                c, sftp = connect(args.host, args.user, password)
                with lock:
                    state["reconnects"] += 1

        try:
            ensure_conn()
        except Exception as e:
            with lock:
                state["failed"].append({"rel": "CONNECT", "error": str(e)})
            give_up.set()
            return 1

        made: set[str] = set()
        try:
            while not give_up.is_set():
                if drive_down.is_set():
                    time.sleep(1)
                    continue
                try:
                    local, remote, size = q.get_nowait()
                except queue.Empty:
                    return 0
                ok = False
                last_err = ""
                for attempt in range(3):
                    if give_up.is_set():
                        break
                    try:
                        # 本地读取先试开一次：网络盘掉线时不消耗上传重试次数
                        with local.open("rb") as probe:
                            probe.read(1)
                    except OSError as e:
                        last_err = f"本地盘不可用: {e}"
                        with lock:
                            n = state["read_err"].get(remote, 0) + 1
                            state["read_err"][remote] = n
                        if n >= args.max_read_retries:
                            break
                        drive_down.set()
                        q.put((local, remote, size))
                        time.sleep(1)
                        continue
                    try:
                        ensure_conn()
                        d = os.path.dirname(remote)
                        if d not in made:
                            cur = ""
                            for seg in d.split("/"):
                                if not seg:
                                    continue
                                cur += "/" + seg
                                if cur not in made:
                                    try:
                                        sftp.stat(cur)
                                    except IOError:
                                        sftp.mkdir(cur)
                                    made.add(cur)
                        with sftp.file(remote, "wb") as rf:
                            rf.set_pipelined(True)
                            with local.open("rb") as f:
                                while True:
                                    b = f.read(256 * 1024)
                                    if not b:
                                        break
                                    rf.write(b)
                        if sftp.stat(remote).st_size == size:
                            ok = True
                            break
                        last_err = "size mismatch"
                    except Exception as e:  # noqa: BLE001
                        last_err = str(e)
                        # 可能是 SSH 或本地盘瞬断，下一轮 ensure_conn/探测会处理
                        time.sleep(1 + attempt)
                with lock:
                    state["done"] += 1
                    state["bytes"] += size if ok else 0
                    if not ok:
                        state["failed"].append({"rel": remote, "error": last_err})
                    if state["done"] % 20 == 0 or state["done"] == len(todo) or not ok:
                        dt = time.time() - state["t0"]
                        rate = state["bytes"] / 1048576 / max(dt, 0.1)
                        eta = (total_bytes - state["bytes"]) / 1048576 / max(rate, 0.01) / 60
                        log(f"[upload] {state['done']}/{len(todo)} | "
                            f"{state['bytes']/1048576:.0f}/{total_bytes/1048576:.0f} MB | "
                            f"{rate:.2f} MB/s | ETA {eta:.0f} min | "
                            f"fail {len(state['failed'])} | 重连 {state['reconnects']}")
                q.task_done()
        finally:
            for obj in (sftp, c):
                if obj is not None:
                    try:
                        obj.close()
                    except Exception:
                        pass
        return 0

    threads = [threading.Thread(target=worker) for _ in range(min(args.workers, len(todo)))]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    give_up.set()

    left = q.qsize()
    log(f"[upload] 结束：成功 {state['done'] - len(state['failed'])}，失败 {len(state['failed'])}，"
        f"未取 {left}，SSH 重连 {state['reconnects']} 次，"
        f"耗时 {(time.time()-state['t0'])/60:.1f} min")
    if state["failed"] or left:
        Path(args.failed_log).write_text(
            json.dumps({"failed": state["failed"], "untaken": left}, ensure_ascii=False, indent=1),
            encoding="utf-8",
        )
        for x in state["failed"][:5]:
            log("  FAIL " + json.dumps(x, ensure_ascii=False))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
