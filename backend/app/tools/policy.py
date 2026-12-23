"""政策检索工具：BM25 + jieba 分词，按「条款」粒度切分，返回可引用出处。

为什么不用向量库：DeepSeek 没有 embedding 接口，本地 embedding 模型需要额外下载，
在政策这种「短文本 + 关键词明确」的场景下 BM25 已经够用，且完全离线、可复现。
"""

from __future__ import annotations

import re
from functools import lru_cache

import jieba
from langchain_core.tools import tool
from rank_bm25 import BM25Okapi

from .. import config
from ._common import ok

STOPWORDS = set("的了是在有和与及或等吗呢吧啊哦嗯请把被让给向从到对为以之于而但又也还"
                "我你他她它们这那哪什怎几多少能可会要是得地就才都只每各")
TOKEN_PATTERN = re.compile(r"[\u4e00-\u9fffA-Za-z0-9]+")


def tokenize(text: str) -> list[str]:
    text = text.lower()
    tokens: list[str] = []
    for seg in TOKEN_PATTERN.findall(text):
        for tok in jieba.lcut(seg):
            tok = tok.strip()
            if not tok or tok in STOPWORDS:
                continue
            tokens.append(tok)
    return tokens


def _parse_policy_file(path) -> list[dict[str, str]]:
    raw = path.read_text(encoding="utf-8")
    lines = raw.splitlines()
    title = path.stem.split("_", 1)[-1]
    for line in lines:
        if line.startswith("# "):
            title = line[2:].strip()
            break

    chunks: list[dict[str, str]] = []
    heading = None
    body: list[str] = []
    for line in lines:
        if line.startswith("## "):
            if heading:
                chunks.append({
                    "source": f"《{title}》{heading}",
                    "policy": title,
                    "clause": heading,
                    "text": f"{heading}\n" + "\n".join(body).strip(),
                })
            heading = line[3:].strip()
            body = []
        elif line.startswith("# "):
            continue
        else:
            body.append(line)
    if heading:
        chunks.append({
            "source": f"《{title}》{heading}",
            "policy": title,
            "clause": heading,
            "text": f"{heading}\n" + "\n".join(body).strip(),
        })
    return chunks


@lru_cache(maxsize=1)
def _index() -> tuple[list[dict[str, str]], BM25Okapi]:
    chunks: list[dict[str, str]] = []
    for path in sorted(config.POLICY_DIR.glob("*.md")):
        chunks.extend(_parse_policy_file(path))
    if not chunks:
        raise RuntimeError(f"政策目录为空：{config.POLICY_DIR}")
    # 把政策名拼进索引文本，命中政策名时能整体提权，召回更稳
    corpus = [tokenize(f"{c['policy']} {c['text']}") for c in chunks]
    return chunks, BM25Okapi(corpus)


@lru_cache(maxsize=1)
def policy_titles() -> set[str]:
    """全部政策名。校验节点用它判断答案里引用的《政策名》是否真实存在。"""
    chunks, _ = _index()
    return {c["policy"] for c in chunks}


@tool
def search_policy(query: str, top_k: int = 4) -> str:
    """检索店铺政策条款（退换货、退款、价保、发票、物流、会员、隐私等）。

    参数 query 为用户问题的关键词描述，如「超过七天还能退货吗」「退款运费退不退」；
    top_k 返回条数，默认 4，最大 8。
    回答政策类问题时**必须**先调用本工具，并引用返回的条款出处，不得凭记忆作答。
    """
    top_k = max(1, min(int(top_k), 8))
    chunks, bm25 = _index()
    scores = bm25.get_scores(tokenize(query))
    ranked = sorted(range(len(chunks)), key=lambda i: scores[i], reverse=True)[:top_k]

    hits = []
    for i in ranked:
        if scores[i] <= 0:
            continue
        c = chunks[i]
        hits.append({
            "出处": c["source"],
            "政策": c["policy"],
            "条款": c["clause"],
            "内容": c["text"],
            "相关度": round(float(scores[i]), 3),
        })

    return ok(
        query=query,
        命中条数=len(hits),
        条款=hits,
        提示=("未检索到相关条款时，应告知用户暂无对应规则并建议转人工，不得编造政策"
              if not hits else "回答时请引用「出处」字段"),
    )


@tool
def list_policies() -> str:
    """列出店内全部政策文件及其条款清单，用于用户问「你们有什么规定」或需要兜底时确认。"""
    chunks, _ = _index()
    by_policy: dict[str, list[str]] = {}
    for c in chunks:
        by_policy.setdefault(c["policy"], []).append(c["clause"])
    return ok(政策数量=len(by_policy),
              政策=[{"政策": k, "条款": v} for k, v in by_policy.items()])
