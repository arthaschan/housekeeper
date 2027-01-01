"""文本向量化：字符 n-gram 哈希 + 符号。

为什么不用外部 embedding：这套系统要能在没有网络的现场直接演示，
而哈希向量对中文条款、话术类文本的可比性足够（相同 n-gram 落到同一维）。
它的短板是识别不了同义改写 —— 所以检索侧必须同时保留 BM25，
两条腿走路才是这里的默认，而不是兜底。
"""
from __future__ import annotations

import hashlib
import math
import re
from array import array

from app import config
from app.rag.zh import normalize_for_match

_CJK = re.compile(r"[\u4e00-\u9fff]+")
_ASCII = re.compile(r"[a-zA-Z0-9]+")


def tokenize_normalized(normalized_lower: str) -> list[str]:
    """对已做过 normalize_for_match().lower() 的文本切词，避免重复跑繁简/粤语规则。"""
    if not normalized_lower:
        return []
    low = normalized_lower
    tokens: list[str] = [m.group() for m in _ASCII.finditer(low)]
    for seg in _CJK.findall(low):
        if len(seg) == 1:
            tokens.append(seg)
            continue
        tokens.extend(seg[i : i + 2] for i in range(len(seg) - 1))
        tokens.extend(seg)  # 整段也保留，提升专有名词命中
    return tokens


def tokenize(text: str) -> list[str]:
    """中文按二元组、英文按词切分。BM25 与哈希向量共用同一套 token。"""
    # 统一繁简 + 粤语词书面化：文档入库与提问都过同一层，字面才能对上
    return tokenize_normalized(normalize_for_match(text).lower() if text else "")


def _hash_vector(text: str, dim: int) -> list[float]:
    vec = [0.0] * dim
    toks = tokenize(text)
    if not toks:
        return vec
    for tok in toks:
        h = hashlib.md5(tok.encode()).digest()
        idx = int.from_bytes(h[:4], "big") % dim
        sign = 1.0 if h[4] % 2 == 0 else -1.0
        # 长 token 权重更高（更可能是专有名词）
        vec[idx] += sign * (1.0 + 0.35 * math.log(1 + len(tok)))
    return _l2(vec)


def _l2(vec: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vec))
    if norm <= 1e-12:
        return vec
    return [v / norm for v in vec]


def embed_texts(texts: list[str]) -> list[list[float]]:
    dim = config.EMBEDDING_DIM
    return [_hash_vector(t, dim) for t in texts]


def embed_one(text: str) -> list[float]:
    return embed_texts([text])[0]


# ---------------------------------------------------------------- 序列化
def to_blob(vec: list[float]) -> bytes:
    return array("f", vec).tobytes()


def from_blob(blob: bytes | None) -> list[float]:
    if not blob:
        return []
    a = array("f")
    a.frombytes(blob)
    return list(a)


def cosine(a: list[float], b: list[float]) -> float:
    if not a or not b or len(a) != len(b):
        return 0.0
    return sum(x * y for x, y in zip(a, b))
