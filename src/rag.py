"""RAG 검색·답변과 품질 평가

- 검색기: Dense(Qdrant 벡터 검색) / Sparse(BM25, 문자 bigram) / Hybrid(RRF 결합)
- 메타데이터 필터: 질문에서 청구번호를 추출하거나 상품 컨텍스트가 있으면 payload 필터 적용
- 평가: 청킹 전략(fixed vs structure) × 검색기 × 필터 유무 → Hit@1·Hit@3·MRR@5, 검색 결과 PII 노출 건수
- 답변: 상위 근거 청크에서 질문과 가장 가까운 문장을 인용하는 추출형 답변(출처 표기).
  생성형 LLM에 그대로 넘길 수 있도록 근거를 담은 프롬프트(llm_prompt)도 함께 만든다.
"""
import json, os, re, sys

import numpy as np
import pandas as pd
from qdrant_client import QdrantClient
from qdrant_client.models import FieldCondition, Filter, MatchValue
from rank_bm25 import BM25Okapi

sys.path.insert(0, os.path.dirname(__file__))
from embed import Embedder  # noqa: E402
from pipeline import has_pii  # noqa: E402

ROOT = sys.argv[1] if len(sys.argv) > 1 else "."
GOLD, SILVER = os.path.join(ROOT, "data", "gold"), os.path.join(ROOT, "data", "silver")


def toks(t):
    t = re.sub(r"\s+", "", t)
    return [t[i:i + 2] for i in range(len(t) - 1)]


class Retriever:
    def __init__(self, qc, strategy):
        self.qc, self.name = qc, f"chunks_{strategy}"
        self.chunks = pd.read_parquet(os.path.join(SILVER, f"chunks_{strategy}.parquet")).reset_index(drop=True)
        self.emb = Embedder.load(os.path.join(GOLD, f"embedder_{strategy}.pkl"))
        self.bm25 = BM25Okapi([toks(t) for t in self.chunks.text])

    def _mask(self, flt):
        m = np.ones(len(self.chunks), bool)
        for k, v in (flt or {}).items():
            m &= (self.chunks[k] == v).values
        return m

    def dense(self, q, k, flt=None):
        f = Filter(must=[FieldCondition(key=kk, match=MatchValue(value=v)) for kk, v in flt.items()]) if flt else None
        res = self.qc.query_points(self.name, query=self.emb.encode([q])[0].tolist(), query_filter=f, limit=k).points
        return [p.id for p in res]

    def sparse(self, q, k, flt=None):
        s = self.bm25.get_scores(toks(q))
        s[~self._mask(flt)] = -1e9
        return list(np.argsort(-s)[:k])

    def hybrid(self, q, k, flt=None, rrf_k=60):
        sc = {}
        for ranks in (self.dense(q, 50, flt), self.sparse(q, 50, flt)):
            for r, i in enumerate(ranks):
                sc[i] = sc.get(i, 0) + 1 / (rrf_k + r + 1)
        return [i for i, _ in sorted(sc.items(), key=lambda x: -x[1])[:k]]

    def search(self, method, q, k=5, flt=None):
        return getattr(self, method)(q, k, flt)


def infer_filter(row, use_filter):
    if not use_filter:
        return None
    m = re.search(r"CL\d{5}", row.question)
    if m:
        return {"claim_id": m.group(0)}
    if isinstance(row.product_id, str) and row.product_id:
        return {"product_id": row.product_id}
    return None


def answer(ret, q, flt=None, k=3):
    ids = ret.search("hybrid", q, k, flt)
    ctx = ret.chunks.iloc[ids]
    qt = set(toks(re.sub(r"(CL|PL)\d{5}", "", q)))
    best = max(((s.strip(), len(qt & set(toks(s))) / np.sqrt(len(set(toks(s))) + 1), r.chunk_id)
                for r in ctx.itertuples() for s in re.split(r"(?<=다\.)|(?<=요\.)| / ", r.text) if s.strip() and not s.startswith("[")), key=lambda x: x[1])
    prompt = "다음 근거만 사용해 질문에 답하고 근거 ID를 인용하세요.\n" + "\n".join(f"[{r.chunk_id}] {r.text}" for r in ctx.itertuples()) + f"\n질문: {q}"
    return {"question": q, "answer": best[0], "citation": best[2], "filter": flt, "contexts": ctx[["chunk_id", "text"]].to_dict("records"), "llm_prompt": prompt}


def main():
    ev = pd.read_csv(os.path.join(ROOT, "data", "raw", "eval", "rag_eval_set.csv"), keep_default_na=False)
    qc = QdrantClient(path=os.path.join(GOLD, "qdrant"))
    results, per_q = [], []
    rets = {s: Retriever(qc, s) for s in ["fixed", "structure"]}
    for strat, ret in rets.items():
        for method in ["dense", "sparse", "hybrid"]:
            for use_f in [False, True]:
                hits1 = hits3 = rr = pii = 0
                for row in ev.itertuples():
                    ids = ret.search(method, row.question, 5, infer_filter(row, use_f))
                    keys = ret.chunks.gold_key.iloc[ids].tolist()
                    pii += int(ret.chunks.text.iloc[ids].map(has_pii).sum())
                    rank = next((i + 1 for i, kk in enumerate(keys) if kk == row.gold_key), None)
                    hits1 += rank == 1; hits3 += bool(rank and rank <= 3); rr += 1 / rank if rank else 0
                    if strat == "structure" and method == "hybrid" and use_f:
                        per_q.append({"question": row.question, "source": row.gold_source, "rank": rank})
                n = len(ev)
                results.append({"chunking": strat, "retriever": method, "metadata_filter": use_f,
                                "hit@1": round(hits1 / n, 3), "hit@3": round(hits3 / n, 3), "mrr@5": round(rr / n, 3), "pii_in_context": pii})
    res = pd.DataFrame(results)
    print(res.to_string(index=False))
    demos = []
    best = rets["structure"]
    for q, f in [("음주운전 사고도 자차 보상이 되나요?", {"product_id": "P-AUTO"}),
                 ("실손 청구할 때 진단서가 꼭 필요한가요?", {"product_id": "P-HLTH"}),
                 ("화재로 집에 못 살게 되면 숙박비를 받을 수 있나요?", {"product_id": "P-HOME"}),
                 (ev[ev.gold_source == "ocr"].question.iloc[0], None),
                 ("보험금 지급이 늦어진다는 불만 상담 사례", {"source": "stt"})]:
        f = f or infer_filter(ev[ev.question == q].iloc[0], True)
        demos.append(answer(best, q, f))
    qc.close()
    os.makedirs(os.path.join(ROOT, "reports"), exist_ok=True)
    json.dump({"n_questions": len(ev), "by_source": ev.gold_source.value_counts().to_dict(), "results": results,
               "per_question": per_q, "demos": demos}, open(os.path.join(ROOT, "reports", "rag_eval.json"), "w", encoding="utf-8"),
              ensure_ascii=False, indent=1, default=str)
    for d in demos:
        print("Q:", d["question"], "\nA:", d["answer"], f"[{d['citation']}]")


if __name__ == "__main__":
    main()
