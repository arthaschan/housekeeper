"""压缩包读取：把上传的压缩文件安全展开成可入库的单个文件。

支持：
- zip（标准库，无需额外依赖）
- tar / tar.gz / tgz / tar.bz2 / tbz2 / tar.xz / txz（标准库）
- rar / 7z / gz / bz2 / xz 等（libarchive-c，系统自带 libarchive：Ubuntu 与 macOS 均有）

安全边界：
- 拒绝绝对路径、盘符与 `..`（防目录穿越）；隐藏文件与 __MACOSX 静默忽略
- 单包最多处理 500 个文件、解压后总量不超过 2GB（防压缩炸弹）
- 递归展开嵌套压缩包，最多 2 层
- 只落盘支持入库的格式（pdf / pptx / docx / md / txt），其余记入 skipped 返回
"""
from __future__ import annotations

import shutil
import tarfile
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path

#: 复合后缀要排在单后缀前面判断
ARCHIVE_SUFFIXES = (
    ".tar.gz", ".tar.bz2", ".tar.xz",
    ".tgz", ".tbz2", ".txz",
    ".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz",
)

MAX_MEMBERS = 500
MAX_TOTAL_BYTES = 2 * 1024 ** 3
MAX_DEPTH = 2
CHUNK = 1024 * 1024
SKIP_REPORT_LIMIT = 80


@dataclass
class Extracted:
    rel: str
    path: Path
    size: int


def archive_suffix(name: str) -> str | None:
    low = name.lower()
    for suf in ARCHIVE_SUFFIXES:
        if low.endswith(suf):
            return suf
    return None


def is_archive(name: str) -> bool:
    return archive_suffix(name) is not None


def strip_archive_suffix(name: str) -> str:
    low = name.lower()
    for suf in ARCHIVE_SUFFIXES:
        if low.endswith(suf):
            return name[: len(name) - len(suf)]
    return name


def archive_stem(name: str) -> str:
    base = Path(strip_archive_suffix(name)).name
    return Path(base).stem or base or "archive"


class _BudgetStop(Exception):
    pass


class _Extractor:
    def __init__(self, dest: Path, supported: set[str],
                 max_members: int = MAX_MEMBERS, max_bytes: int = MAX_TOTAL_BYTES):
        self.dest = dest
        self.supported = supported
        self.max_members = max_members
        self.max_bytes = max_bytes
        self.members = 0
        self.bytes = 0
        self.stop = False
        self.out: list[Extracted] = []
        self.skipped: list[dict] = []
        self.skipped_total = 0

    # ---- 公共入口 ----
    def run(self, src: Path, out_dir: Path, depth: int = 0) -> tuple[list[Extracted], list[dict], int]:
        kind = archive_suffix(src.name) or ""
        try:
            if kind == ".zip":
                self._zip(src, out_dir, depth)
            elif kind in (".tar", ".tar.gz", ".tar.bz2", ".tar.xz", ".tgz", ".tbz2", ".txz"):
                self._tar(src, out_dir, depth)
            elif kind in (".gz", ".bz2", ".xz"):
                self._single_compressed(src, out_dir, depth)
            else:
                self._libarchive(src, out_dir, depth)
        except Exception as exc:  # noqa: BLE001
            if depth == 0:
                raise ValueError(f"压缩包无法读取或已损坏：{exc}") from exc
            self._skip(src.name, f"嵌套压缩包损坏：{exc}")
        return self.out, self.skipped, self.skipped_total

    # ---- 各种容器 ----
    def _zip(self, src: Path, out_dir: Path, depth: int) -> None:
        with zipfile.ZipFile(src) as z:
            for info in z.infolist():
                if self.stop:
                    break
                if info.is_dir():
                    continue
                if info.flag_bits & 0x1:
                    self._skip(info.filename, "加密的压缩包，无法读取")
                    continue
                self._handle(
                    info.filename, info.file_size,
                    lambda info=info, z=z: self._iter_zip(z, info),
                    out_dir, depth,
                )

    @staticmethod
    def _iter_zip(z: zipfile.ZipFile, info: zipfile.ZipInfo):
        with z.open(info) as f:
            while True:
                chunk = f.read(CHUNK)
                if not chunk:
                    break
                yield chunk

    def _tar(self, src: Path, out_dir: Path, depth: int) -> None:
        with tarfile.open(src, mode="r:*") as t:
            for m in t:
                if self.stop:
                    break
                if not m.isfile():
                    continue
                self._handle(
                    m.name, m.size,
                    lambda m=m, t=t: self._iter_tar(t, m),
                    out_dir, depth,
                )

    @staticmethod
    def _iter_tar(t: tarfile.TarFile, m: tarfile.TarInfo):
        f = t.extractfile(m)
        if f is None:
            return
        with f:
            while True:
                chunk = f.read(CHUNK)
                if not chunk:
                    break
                yield chunk

    def _single_compressed(self, src: Path, out_dir: Path, depth: int) -> None:
        """单个文件被 gz / bz2 / xz 压缩：用标准库解压，内层文件名去掉压缩后缀。"""
        import bz2
        import gzip
        import lzma

        kind = archive_suffix(src.name) or ""
        opener_mod = {".gz": gzip, ".bz2": bz2, ".xz": lzma}[kind]
        inner_name = Path(strip_archive_suffix(src.name)).name
        if not inner_name:
            self._skip(src.name, "压缩包内没有文件名")
            return
        rel = _safe_rel(inner_name)
        if rel is None:
            self._skip(src.name, "路径不安全，已跳过")
            return

        def chunks():
            with opener_mod.open(src, "rb") as f:
                while True:
                    chunk = f.read(CHUNK)
                    if not chunk:
                        break
                    yield chunk

        if is_archive(inner_name) and depth < MAX_DEPTH:
            tmp = out_dir / ".nested" / uuid.uuid4().hex / inner_name
            if self._save(tmp, chunks, 0, inner_name):
                nested_out = out_dir / archive_stem(inner_name)
                try:
                    self.run(tmp, nested_out, depth + 1)
                finally:
                    shutil.rmtree(tmp.parent, ignore_errors=True)
            return

        if rel.suffix.lower() not in self.supported:
            self._skip(src.name, "解压后不是支持的文件格式")
            return
        target = out_dir / rel.name
        if self._save(target, chunks, 0, inner_name):
            self.out.append(Extracted(rel=rel.name, path=target, size=target.stat().st_size))

    def _libarchive(self, src: Path, out_dir: Path, depth: int) -> None:
        try:
            import libarchive
        except ImportError as exc:
            raise ValueError("服务器未安装 libarchive 解压支持，请改用 zip / tar / tar.gz 压缩包") from exc
        with libarchive.file_reader(str(src)) as arch:
            for entry in arch:
                if self.stop:
                    break
                if not getattr(entry, "isfile", False):
                    continue
                self._handle(
                    entry.pathname, entry.size or 0,
                    entry.get_blocks,
                    out_dir, depth,
                )

    # ---- 单个条目 ----
    def _handle(self, name: str, size: int, opener, out_dir: Path, depth: int) -> None:
        rel = _safe_rel(name)
        if rel is None:
            self._skip(name, "路径不安全（绝对路径或包含 ..），已跳过")
            return
        if any(p.startswith(".") or p == "__MACOSX" for p in rel.parts):
            return
        rel_str = "/".join(rel.parts)

        self.members += 1
        if self.members > self.max_members:
            self.stop = True
            self._skip(rel_str, f"超过单个压缩包 {self.max_members} 个文件上限，其余文件未处理")
            return

        suffix = rel.suffix.lower()
        nested = is_archive(rel.name) and depth < MAX_DEPTH
        if suffix not in self.supported and not nested:
            # 目录里的 .DS_Store 之类已在上面跳过，这里只报真正不支持的格式
            if suffix:
                self._skip(rel_str, "不支持的格式")
            return

        if nested:
            tmp = out_dir / ".nested" / uuid.uuid4().hex / rel.name
            if self._save(tmp, opener, size, rel_str):
                nested_out = out_dir / rel.parent / archive_stem(rel.name)
                try:
                    self.run(tmp, nested_out, depth + 1)
                finally:
                    shutil.rmtree(tmp.parent, ignore_errors=True)
            return

        target = out_dir.joinpath(*rel.parts)
        if self._save(target, opener, size, rel_str):
            self.out.append(Extracted(rel=rel_str, path=target, size=target.stat().st_size))

    def _save(self, target: Path, opener, size: int, rel_str: str) -> bool:
        if size and self.bytes + size > self.max_bytes:
            self._skip(rel_str, "解压后总大小超过上限，已跳过")
            return False
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            with open(target, "wb") as f:
                for chunk in opener():
                    self.bytes += len(chunk)
                    if self.bytes > self.max_bytes:
                        raise _BudgetStop
                    f.write(chunk)
        except _BudgetStop:
            target.unlink(missing_ok=True)
            self.stop = True
            self._skip(rel_str, "解压后总大小超过上限，其余文件未处理")
            return False
        except Exception as exc:  # noqa: BLE001
            target.unlink(missing_ok=True)
            self._skip(rel_str, f"解压失败：{exc}")
            return False
        return True

    def _skip(self, name: str, reason: str) -> None:
        self.skipped_total += 1
        if len(self.skipped) < SKIP_REPORT_LIMIT:
            self.skipped.append({"name": name, "reason": reason})


def _safe_rel(name: str) -> Path | None:
    """把压缩包里的路径变成安全相对路径；不安全返回 None。"""
    if not name:
        return None
    raw = str(name).replace("\\", "/").strip()
    if raw.startswith("/") or (len(raw) > 1 and raw[1] == ":"):
        return None
    parts: list[str] = []
    for p in raw.split("/"):
        if p in ("", "."):
            continue
        if p == "..":
            return None
        parts.append(p)
    if not parts:
        return None
    return Path(*parts)


def extract_archive(src: Path, dest: Path, *, supported: set[str],
                    max_members: int = MAX_MEMBERS,
                    max_bytes: int = MAX_TOTAL_BYTES) -> tuple[list[Extracted], list[dict], int]:
    """展开压缩包，返回 (可入库文件列表, 跳过明细, 跳过总数)。"""
    dest.mkdir(parents=True, exist_ok=True)
    ex = _Extractor(dest, supported, max_members=max_members, max_bytes=max_bytes)
    return ex.run(src, dest, depth=0)
