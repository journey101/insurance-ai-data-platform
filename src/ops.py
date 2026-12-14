"""프로젝트 4. AI 데이터 운영: 운영 단계에서 생기는 데이터 문제를 파이프라인으로 해결

A. 계약 시점 약관 검색  : 약관 개정판·특별약관·별표를 메타데이터(시행 기간·문서 구분·특약명)로 적재하고
                          계약일 기준 시행 버전 + 가입 특약으로 검색 범위를 제한
B. OCR 필드 단위 검증   : 문서 평균 신뢰도 대신 필드별 임계값 + 업무 규칙(금액 합계·KCD 형식·날짜 순서)으로
                          '신뢰도는 높지만 틀린 값'을 잡고, 검수는 문제 필드에만 배정
C. 증분 색인            : 청크 내용 해시로 추가·변경·삭제분만 다시 임베딩, 임베딩 모델 버전이 다르면 전체 재색인,
                          색인–원천 정합성 검사와 전체 재색인 결과 동일성 검증
결과: reports/ops/*.json, 품질 게이트(D)는 src/quality_gate.py

    python src/ops.py .
"""
import csv, glob, hashlib, json, os, re, shutil, sys, time
from collections import Counter

import numpy as np
import pandas as pd
from pypdf import PdfReader
from qdrant_client import QdrantClient
from qdrant_client.models import (Distance, FieldCondition, Filter, MatchAny, MatchValue, PointStruct, Range,
                                  VectorParams)
from rank_bm25 import BM25Okapi

sys.path.insert(0, os.path.dirname(__file__))
from embed import Embedder  # noqa: E402
from rag import toks  # noqa: E402

ROOT = sys.argv[1] if len(sys.argv) > 1 else "."
RAW = os.path.join(ROOT, "data", "raw", "ops")
WORK = os.path.join(ROOT, "data", "gold", "ops")
OUT = os.path.join(ROOT, "reports", "ops")
FAR = 99991231


def ymd(s):
    return int(s.replace("-", ""))


# ───────────────────────── A. 계약 시점 약관 검색 ─────────────────────────
def parse_terms_versions():
    """개정판 PDF → 조항 단위 청크 + 메타데이터(상품·시행 기간·문서 구분·특약명)"""
    rows = []
    for path in sorted(glob.glob(os.path.join(RAW, "terms_versions", "*.pdf"))):
        product, eff = os.path.basename(path).split("_")[:2]
        lines = [l.strip() for l in "\n".join(p.extract_text() for p in PdfReader(path).pages).splitlines() if l.strip()]
        assert f"시행일 {eff}" in lines[0], f"시행일 표기 불일치: {path}"
        doc, rider, cur, buf = None, None, None, []

        def flush():
            if cur:
                rows.append({"product_id": product, "eff_from": ymd(eff), "doc_type": doc, "rider": rider or "",
                             "article": cur, "text": "".join(buf)})
        for l in lines[1:]:
            m = re.match(r"^\[(보통약관|특별약관|별표\d+)\]\s*(.*)$", l)
            if m:
                flush(); cur, buf = None, []
                doc = "별표" if m.group(1).startswith("별표") else m.group(1)
                rider = m.group(2) if doc == "특별약관" else None
            elif re.match(r"^(제\d+조|별표\d+)\(", l):
                flush(); cur, buf = l, []
            else:
                buf.append(l)
        flush()
    df = pd.DataFrame(rows)
    # 시행 종료일 = 같은 상품의 다음 개정 시행일 (SCD2와 같은 방식)
    nxt = {p: sorted(g.eff_from.unique()) for p, g in df.groupby("product_id")}
    df["eff_to"] = [next((e for e in nxt[r.product_id] if e > r.eff_from), FAR) for r in df.itertuples()]
    df["key"] = [f"{r.doc_type}|{(r.rider + '|') if r.rider else ''}{r.article}" for r in df.itertuples()]
    df["text_full"] = [f"{r.rider + ' ' if r.rider else ''}{r.article} {r.text}" for r in df.itertuples()]
    return df.reset_index(drop=True)


class TermsIndex:
    """Dense(Qdrant, payload 필터) + BM25 → RRF. 필터 조건은 Qdrant와 BM25에 같은 정의로 적용"""

    def __init__(self, df, qc, name="terms_versions", dim=256, method="hybrid"):
        self.df, self.qc, self.name, self.method = df, qc, name, method
        self.emb = Embedder.fit(df.text_full.tolist(), dim=dim)
        vec = self.emb.encode(df.text_full.tolist())
        qc.create_collection(self.name, vectors_config=VectorParams(size=vec.shape[1], distance=Distance.COSINE))
        qc.upsert(self.name, [PointStruct(id=i, vector=vec[i].tolist(), payload={k: (int(v) if isinstance(v, np.integer) else v)
                  for k, v in r.items() if k != "text_full"}) for i, r in enumerate(df.to_dict("records"))])
        self.bm25 = BM25Okapi([toks(t) for t in df.text_full])

    @staticmethod
    def spec(row, mode):
        """mode=product: 현재 방식(상품 필터만) / pit: 계약일 기준 시행 버전 + 가입 특약"""
        s = {"product_id": row["product_id"]}
        if mode == "pit":
            s["date"] = ymd(row["contract_date"])
            s["riders"] = [x for x in str(row.get("riders") or "").split(";") if x]
        return s

    def qfilter(self, s):
        must = [FieldCondition(key="product_id", match=MatchValue(value=s["product_id"]))]
        if "date" in s:
            must += [FieldCondition(key="eff_from", range=Range(lte=s["date"])),
                     FieldCondition(key="eff_to", range=Range(gt=s["date"]))]
            should = [FieldCondition(key="doc_type", match=MatchAny(any=["보통약관", "별표"]))]
            if s["riders"]:
                should.append(FieldCondition(key="rider", match=MatchAny(any=s["riders"])))
            must.append(Filter(should=should))
        return Filter(must=must)

    def mask(self, s):
        d = self.df
        m = (d.product_id == s["product_id"]).to_numpy(copy=True)
        if "date" in s:
            m &= ((d.eff_from <= s["date"]) & (d.eff_to > s["date"])).values
            m &= (d.doc_type.isin(["보통약관", "별표"]) | d.rider.isin(s["riders"])).values
        return m

    def search(self, q, s, k=3):
        dense = [p.id for p in self.qc.query_points(self.name, query=self.emb.encode([q])[0].tolist(),
                                                    query_filter=self.qfilter(s), limit=50).points]
        if self.method == "dense":
            return dense[:k]
        sc = self.bm25.get_scores(toks(q)); sc[~self.mask(s)] = -1e9
        sparse = [i for i in np.argsort(-sc)[:50] if sc[i] > -1e9]
        rrf = {}
        for ranks in (dense, sparse):
            for r, i in enumerate(ranks):
                rrf[i] = rrf.get(i, 0) + 1 / (60 + r + 1)
        return [i for i, _ in sorted(rrf.items(), key=lambda x: (-x[1], x[0]))[:k]]


def eval_terms(idx, ev, mode):
    res = []
    for row in ev.to_dict("records"):
        top = idx.df.iloc[idx.search(row["question"], idx.spec(row, mode))]
        d = ymd(row["contract_date"])
        applicable = (top.eff_from <= d) & (top.eff_to > d)
        subscribed = [x for x in str(row.get("riders") or "").split(";") if x]
        gold_key = f"{row['gold_doc']}|{row['gold_article']}"
        res.append({
            "question": row["question"], "case": row["case"], "contract_date": row["contract_date"],
            "hit1": bool(len(top) and top.iloc[0].key == gold_key and top.iloc[0].eff_from == ymd(row["gold_version"])),
            "hit3": bool(((top.key == gold_key) & (top.eff_from == ymd(row["gold_version"]))).any()),
            "wrong_version_top3": bool((~applicable).any()),
            "unsubscribed_rider_top3": bool(((top.doc_type == "특별약관") & ~top.rider.isin(subscribed)).any()),
            "top1": f"{top.iloc[0].key} (시행 {top.iloc[0].eff_from})" if len(top) else None,
            "top1_text": top.iloc[0].text if len(top) else None,
        })
    r = pd.DataFrame(res)
    rev = r[r.case == "개정 조항"]
    return {
        "hit1": round(r.hit1.mean(), 3), "hit3": round(r.hit3.mean(), 3),
        "hit1_revised": round(rev.hit1.mean(), 3),
        "wrong_version_top3": round(r.wrong_version_top3.mean(), 3),
        "unsubscribed_rider_top3": round(r.unsubscribed_rider_top3.mean(), 3),
        "n": len(r), "by_case": r.groupby("case").hit1.mean().round(3).to_dict(),
    }, r


def task_a(qc):
    df = parse_terms_versions()
    ev = pd.read_csv(os.path.join(RAW, "eval_terms_pit.csv"), dtype=str).fillna("")
    # 운영 질문에는 가입 특약 외 계약도 섞인다: 특약 미가입 계약으로 같은 보통약관 질문을 다시 묻는다
    idx = TermsIndex(df, qc)
    base, rb = eval_terms(idx, ev, "product")
    pit, rp = eval_terms(idx, ev, "pit")
    examples = []
    for b, p in zip(rb.to_dict("records"), rp.to_dict("records")):
        if not b["hit1"] and p["hit1"] and len(examples) < 4 and p["top1"].split(" (")[0] not in {e["pit_top1"].split(" (")[0] for e in examples}:
            examples.append({"question": b["question"], "contract_date": b["contract_date"], "baseline_top1": b["top1"], "pit_top1": p["top1"],
                             "baseline_text": b["top1_text"], "pit_text": p["top1_text"]})
    checks = {
        "시행 기간 겹침 없음": bool(df.groupby(["product_id", "key"]).apply(
            lambda g: (g.sort_values("eff_from").eff_to.values[:-1] == g.sort_values("eff_from").eff_from.values[1:]).all(),
            include_groups=False).all()),
        "모든 청크에 시행일·문서 구분 메타데이터": bool(df[["eff_from", "eff_to", "doc_type"]].notna().all().all()),
        "특별약관 청크에 특약명": bool((df[df.doc_type == "특별약관"].rider != "").all()),
    }
    return {
        "chunks": len(df), "versions": sorted({f"{r.product_id} {r.eff_from}" for r in df.itertuples()}),
        "doc_types": df.doc_type.value_counts().to_dict(),
        "revised_articles": int(df.groupby(["product_id", "key"]).text.nunique().gt(1).sum()),
        "eval_questions": len(ev), "baseline": base, "pit": pit, "examples": examples, "checks": checks,
    }, idx


# ───────────────────────── B. OCR 필드 단위 검증 ─────────────────────────
DOC_MIN_CONF = 80.0          # 현재 방식: 문서 평균(LINE) 신뢰도 기준
FIELD_MIN = {"critical": 90.0, "other": 80.0}
AMOUNT_FLOOR = 80.0     # 합계 규칙을 통과해도 이 신뢰도 미만 금액은 검수(두 금액이 함께 틀려 합계가 우연히 맞는 경우)
AMOUNT = ["급여 본인부담", "비급여", "합계"]
KCD = re.compile(r"^[A-Z]\d{2}(\.\d)?$")
KCD_MASTER = {"S82.0", "J06.9", "C16.9", "K35.8", "S13.4", "S33.5", "M54.5", "H25.9"}  # 코드 마스터(기준 정보)


def load_ocr_batch():
    docs = []
    for path in sorted(glob.glob(os.path.join(RAW, "ocr_batch", "*.json"))):
        d = json.load(open(path, encoding="utf-8"))
        lines = [b for b in d["Blocks"] if b["BlockType"] == "LINE"]
        kv = {b["Key"]: (b["Value"], b["Confidence"]) for b in d["Blocks"] if b["BlockType"] == "KEY_VALUE"}
        docs.append({"doc_id": d["doc_id"], "claim_id": d["claim_id"], "doc_type": d["doc_type"],
                     "mean_conf": float(np.mean([b["Confidence"] for b in lines])), "fields": kv})
    return docs


def validate_baseline(doc):
    """현재 방식: 문서 평균 신뢰도 < 80이면 문서 전체 검수, 아니면 필드 신뢰도 80 이상만 자동 사용"""
    if doc["mean_conf"] < DOC_MIN_CONF:
        return {k: "review" for k in doc["fields"]}
    return {k: ("auto" if c >= DOC_MIN_CONF else "drop") for k, (v, c) in doc["fields"].items()}


def validate_fields(doc, critical):
    """개선: 필드별 임계값 + 업무 규칙. 규칙으로 검증된 금액은 신뢰도가 낮아도 자동, 규칙 위반은 신뢰도와 무관하게 검수"""
    f = doc["fields"]; out, reason = {}, {}
    for k, (v, c) in f.items():
        th = FIELD_MIN["critical"] if k in critical else FIELD_MIN["other"]
        out[k] = "auto" if c >= th else "review"
        if out[k] == "review":
            reason[k] = f"신뢰도 {c:.0f} < {th:.0f}"
    if all(k in f for k in AMOUNT):
        try:
            ok = int(f["급여 본인부담"][0]) + int(f["비급여"][0]) == int(f["합계"][0])
        except ValueError:
            ok = False
        floor = min(f[k][1] for k in AMOUNT) >= AMOUNT_FLOOR
        for k in AMOUNT:
            out[k] = "auto" if ok and floor else "review"
            if ok and floor:
                reason.pop(k, None)
            elif not ok:
                reason[k] = "합계 ≠ 급여 + 비급여"
            else:
                reason[k] = f"합계 일치, 금액 신뢰도 {f[k][1]:.0f} < {AMOUNT_FLOOR:.0f}"
    if "질병분류코드" in f:
        v = f["질병분류코드"][0]
        if not KCD.match(v) or v not in KCD_MASTER:
            out["질병분류코드"] = "review"; reason["질병분류코드"] = "KCD 형식·코드 마스터 불일치"
    if "발병일" in f and "진단일" in f:
        a, b = f["발병일"][0], f["진단일"][0]
        bad = not (re.match(r"^\d{4}-\d{2}-\d{2}$", a) and re.match(r"^\d{4}-\d{2}-\d{2}$", b)) or a > b or b > "2026-12-31"
        if bad:
            for k in ("발병일", "진단일"):
                out[k] = "review"; reason[k] = "발병일 > 진단일 또는 미래 날짜"
    return out, reason


def task_b():
    truth = json.load(open(os.path.join(RAW, "ocr_field_truth.json"), encoding="utf-8"))
    critical = set(truth["critical_fields"])
    err = {(e["doc_id"], e["field"]) for e in truth["errors"]}
    confident = {(e["doc_id"], e["field"]) for e in truth["errors"] if not e["low_quality_scan"]}
    docs = load_ocr_batch()
    n_fields = sum(len(d["fields"]) for d in docs)

    def score(decide):
        review = silent = caught = 0; docs_auto = 0; silent_conf = 0; silent_krw = 0
        diff = {(e["doc_id"], e["field"]): abs(int(e["true"]) - int(e["ocr"])) for e in truth["errors"] if e["field"] in AMOUNT}
        for d in docs:
            dec = decide(d)
            review += sum(v != "auto" for v in dec.values())   # 검수 또는 누락(drop) → 사람이 확인·입력해야 하는 필드
            docs_auto += all(v == "auto" for v in dec.values())
            for k, v in dec.items():
                if (d["doc_id"], k) in err:
                    if v == "auto":
                        silent += 1; silent_conf += (d["doc_id"], k) in confident
                        silent_krw += diff.get((d["doc_id"], k), 0) if k == "합계" else 0
                    else:
                        caught += 1
        return {"review_fields": review, "review_field_rate": round(review / n_fields, 3),
                "errors_caught": caught, "error_recall": round(caught / len(err), 3),
                "silent_errors": silent, "silent_confident_errors": silent_conf, "silent_total_amount_diff_krw": silent_krw,
                "docs_without_review": round(docs_auto / len(docs), 3)}

    base = score(validate_baseline)
    imp = score(lambda d: validate_fields(d, critical)[0])
    for m in (base, imp):
        m["review_precision"] = round(m["errors_caught"] / m["review_fields"], 3) if m["review_fields"] else 0
    reasons = Counter(r for d in docs for r in validate_fields(d, critical)[1].values())
    queue = [{"doc_id": d["doc_id"], "field": k, "reason": r} for d in docs for k, r in validate_fields(d, critical)[1].items()]
    return {"docs": len(docs), "fields": n_fields, "injected_errors": len(err), "confident_errors": len(confident),
            "rules": ["핵심 필드(KCD·날짜) 신뢰도 90 미만 검수, 기타 80. 금액은 합계 규칙 통과 + 신뢰도 80 이상이면 자동", "합계 = 급여 본인부담 + 비급여",
                      "KCD 형식(^[A-Z]\\d{2}(\\.\\d)?$)·코드 마스터 존재", "발병일 ≤ 진단일, 미래 날짜 없음"],
            "baseline": base, "field_validation": imp,
            "review_reasons": dict(Counter(re.sub(r"\d+", "N", k) for k in reasons.elements())),
            "review_queue_sample": queue[:10]}, docs, truth


# ───────────────────────── C. 증분 색인·임베딩 버전 ─────────────────────────
def doc_chunks(docs, corrections=None, withdrawn=()):
    corrections = corrections or {}
    rows = []
    for d in docs:
        if d["claim_id"] in withdrawn:
            continue
        kv = {k: corrections.get((d["doc_id"], k), v) for k, (v, _) in d["fields"].items()}
        text = f"[{d['doc_type']}] 청구 {d['claim_id']} " + " / ".join(f"{k} {v}" for k, v in kv.items())
        rows.append({"chunk_id": d["doc_id"], "claim_id": d["claim_id"], "text": text,
                     "content_hash": hashlib.sha256(text.encode()).hexdigest()})
    return pd.DataFrame(rows)


def pid(chunk_id):
    return int(hashlib.sha256(chunk_id.encode()).hexdigest()[:15], 16)


class DocIndex:
    """청크 ID → Qdrant 포인트 ID 고정, payload에 content_hash·embedder_version 기록"""

    def __init__(self, qc, name, emb, version):
        self.qc, self.name, self.emb, self.version = qc, name, emb, version
        if not qc.collection_exists(name):
            qc.create_collection(name, vectors_config=VectorParams(size=emb.svd.n_components, distance=Distance.COSINE))

    def upsert(self, ch):
        if not len(ch):
            return 0
        vec = self.emb.encode(ch.text.tolist())
        self.qc.upsert(self.name, [PointStruct(id=pid(r["chunk_id"]), vector=vec[i].tolist(),
                       payload={**r, "embedder_version": self.version}) for i, r in enumerate(ch.to_dict("records"))])
        return len(ch)

    def state(self):
        pts, off = [], None
        while True:
            got, off = self.qc.scroll(self.name, limit=512, offset=off, with_payload=True)
            pts += got
            if off is None:
                return {p.payload["chunk_id"]: (p.payload["content_hash"], p.payload["embedder_version"]) for p in pts}

    def sync(self, ch):
        """원천과 색인을 비교해 추가·변경·삭제분만 반영"""
        cur = self.state()
        src = dict(zip(ch.chunk_id, ch.content_hash))
        stale_model = {c for c, (_, v) in cur.items() if v != self.version}
        if stale_model:
            raise RuntimeError(f"임베딩 모델 버전 불일치 {len(stale_model)}건: 전체 재색인 필요")
        added = [c for c in src if c not in cur]
        changed = [c for c in src if c in cur and cur[c][0] != src[c]]
        removed = [c for c in cur if c not in src]
        self.upsert(ch[ch.chunk_id.isin(added + changed)])
        if removed:
            from qdrant_client.models import PointIdsList
            self.qc.delete(self.name, points_selector=PointIdsList(points=[pid(c) for c in removed]))
        return {"added": len(added), "changed": len(changed), "removed": len(removed), "reembedded": len(added) + len(changed)}

    def consistent(self, ch):
        cur = self.state()
        return {c: h for c, (h, _) in cur.items()} == dict(zip(ch.chunk_id, ch.content_hash))

    def top(self, q, k=5):
        return [p.payload["chunk_id"] for p in self.qc.query_points(self.name, query=self.emb.encode([q])[0].tolist(), limit=k).points]


def embedder_version(emb, corpus_hash):
    return "lsa256-" + hashlib.sha256((corpus_hash + str(emb.svd.n_components) + str(sorted(emb.vec.vocabulary_)[:50])).encode()).hexdigest()[:10]


def task_c(qc, docs, truth):
    reg_path = os.path.join(WORK, "embedder_registry.json")
    day1 = doc_chunks(docs)
    corpus_hash = hashlib.sha256("".join(sorted(day1.content_hash)).encode()).hexdigest()
    emb = Embedder.fit(day1.text.tolist()); ver = embedder_version(emb, corpus_hash)
    emb.save(os.path.join(WORK, f"embedder_{ver}.pkl"))
    registry = {"production": ver, "versions": [{"version": ver, "method": "char_wb 2-4 TF-IDF + SVD 256d", "fit_corpus_sha256": corpus_hash,
                                                 "fit_chunks": len(day1), "status": "production"}]}
    t0 = time.time()
    inc = DocIndex(qc, "claim_docs_incremental", emb, ver)
    inc.upsert(day1); full_sec_day1 = time.time() - t0
    # 다음 날: B의 검수 교정값 반영 + 청구 철회 서류 삭제 + 신규 서류 없음
    withdrawn = set(json.load(open(os.path.join(RAW, "change_batch.json"), encoding="utf-8"))["withdrawn_claims"])
    corrections = {(e["doc_id"], e["field"]): e["true"] for e in truth["errors"]}
    day2 = doc_chunks(docs, corrections, withdrawn)
    t1 = time.time(); diff = inc.sync(day2); inc_sec = time.time() - t1
    # 전체 재색인과 결과가 같은지 검증
    t2 = time.time(); full = DocIndex(qc, "claim_docs_full", emb, ver); full.upsert(day2); full_sec = time.time() - t2
    probes = [f"청구 {c} 진단서" for c in sorted(day2.claim_id.unique())[:20]] + ["합계", "질병분류코드 S82.0", "급여 본인부담"]
    same_topk = all(inc.top(q) == full.top(q) for q in probes)
    # 임베딩 모델을 바꾸면 기존 벡터와 섞이지 않게 차단되는지
    emb2 = Embedder.fit(day2.text.tolist(), dim=128)
    ver2 = embedder_version(emb2, hashlib.sha256("".join(sorted(day2.content_hash)).encode()).hexdigest())
    try:
        DocIndex(qc, "claim_docs_incremental", emb2, ver2).sync(day2); guard = False
    except RuntimeError:
        guard = True
    registry["versions"].append({"version": ver2, "method": "char_wb 2-4 TF-IDF + SVD 128d", "fit_chunks": len(day2),
                                 "status": "candidate(전체 재색인 후 품질 게이트 통과 시 전환)"})
    json.dump(registry, open(reg_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return {"day1_chunks": len(day1), "day2_chunks": len(day2), "diff": diff,
            "reembed_full": len(day2), "reembed_incremental": diff["reembedded"],
            "reembed_saving": round(1 - diff["reembedded"] / len(day2), 3),
            "sec_incremental": round(inc_sec, 2), "sec_full": round(full_sec, 2),
            "index_source_consistent": inc.consistent(day2), "same_topk_as_full_rebuild": same_topk, "probe_queries": len(probes),
            "model_version_guard": guard, "embedder_registry": registry}


def main():
    t0 = time.time()
    if os.path.exists(WORK):
        shutil.rmtree(WORK)
    os.makedirs(WORK); os.makedirs(OUT, exist_ok=True)
    qc = QdrantClient(path=os.path.join(WORK, "qdrant"))
    a, idx = task_a(qc)
    b, docs, truth = task_b()
    c = task_c(qc, docs, truth)
    qc.close()
    rep = {"terms_pit": a, "ocr_field_validation": b, "incremental_index": c, "sec": round(time.time() - t0, 1)}
    json.dump(rep, open(os.path.join(OUT, "ops_report.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1, default=str)
    print(json.dumps({"A_hit1": [a["baseline"]["hit1"], a["pit"]["hit1"]], "A_hit1_revised": [a["baseline"]["hit1_revised"], a["pit"]["hit1_revised"]],
                      "A_wrong_ver": [a["baseline"]["wrong_version_top3"], a["pit"]["wrong_version_top3"]],
                      "A_rider": [a["baseline"]["unsubscribed_rider_top3"], a["pit"]["unsubscribed_rider_top3"]],
                      "B": [b["baseline"], b["field_validation"]], "C": {k: c[k] for k in c if k != "embedder_registry"}},
                     ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
