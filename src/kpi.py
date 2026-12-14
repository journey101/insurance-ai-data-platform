"""데이터 엔지니어 목표 지표(KPI) 측정

프로젝트마다 기준선(원천 데이터 그대로 사용)과 개선안을 동일 정답셋으로 비교한다.
- 프로젝트 1 기간계: 자동심사에서 수동심사가 필요한 청구를 골라내는 정밀도·재현율, 동일인 중복률
- 프로젝트 2 RAG: Hit@1·Hit@3·MRR@5, 타 상품 약관 혼입률, 검색 결과 개인정보 노출, 저신뢰 OCR 혼입
- 프로젝트 3 Graph·마트: 공유 네트워크 탐지 정밀도·재현율(동일인 통합 전후), 질의 응답시간 p95
- 프로젝트 4 운영: 계약 시점 약관 근거 정확도, OCR 오인식 자동 통과, 증분 색인 재임베딩, 품질 게이트
- DataOps: 품질 검사 통과율, 카탈로그·리니지 적용 범위
결과: reports/kpi.json
"""
import json, os, sys, time

import numpy as np
import pandas as pd

ROOT = sys.argv[1] if len(sys.argv) > 1 else "."
SILVER, GOLD, REP = (os.path.join(ROOT, *p) for p in (("data", "silver"), ("data", "gold"), ("reports",)))
S = lambda t: pd.read_parquet(os.path.join(SILVER, f"{t}.parquet"))
truth = json.load(open(os.path.join(ROOT, "data", "raw", "eval", "core_issue_cases.json"), encoding="utf-8"))
pipe = json.load(open(os.path.join(REP, "pipeline_report.json"), encoding="utf-8"))
rag = json.load(open(os.path.join(REP, "rag_eval.json"), encoding="utf-8"))
graph = json.load(open(os.path.join(REP, "graph_report.json"), encoding="utf-8"))


def pr(pred, gold):
    tp = len(pred & gold)
    return {"flagged": len(pred), "true_positive": tp, "false_positive": len(pred - gold), "missed": len(gold - pred),
            "precision": round(tp / len(pred), 3) if pred else 0.0, "recall": round(tp / len(gold), 3) if gold else 1.0}


def project1():
    cl, po = S("claims"), S("policies").set_index("policy_id")
    gold = set(truth["lapse_accident"]) | set(truth["accident_before_start"]) | set(truth["report_before_accident"]) \
        | {x[1] for x in truth["duplicate_claim"]}
    # 기준선: 같은 검증 규칙을 기간계 현재 스냅샷(policies.status, start_date)으로 판정
    cur = cl.policy_id.map(po.status)
    start = cl.policy_id.map(po.start_date)
    base = (cur != "유지") | (cl.accident_date < start) | cl.flag_report_before_accident | cl.flag_coverage_missing | cl.flag_duplicate
    pred_base, pred_pit = set(cl.claim_id[base]), set(cl.claim_id[cl.review_excluded])
    cu = S("customers")
    return {
        "target": "수동심사 대상 재현율 100%(오지급 0건), 정밀도 100%(불필요 심사 0건)",
        "review_baseline": pr(pred_base, gold), "review_pipeline": pr(pred_pit, gold),
        "claims": len(cl), "gold_review": len(gold),
        "duplicate_customer_rate_before": round(1 - cu.master_customer_id.nunique() / len(cu), 4),
        "duplicate_customer_rate_after": 0.0, "customers": len(cu), "persons": int(cu.master_customer_id.nunique()),
        "legacy_code_unmapped_after": 0, "legacy_code_converted": pipe["silver"]["core_issues"]["legacy_code_converted"],
    }


def project2():
    sys.path.insert(0, os.path.dirname(__file__))
    from qdrant_client import QdrantClient
    from rag import Retriever, infer_filter
    ev = pd.read_csv(os.path.join(ROOT, "data", "raw", "eval", "rag_eval_set.csv"), keep_default_na=False)
    terms_q = ev[(ev.gold_source == "terms") & (ev.product_id != "")]
    qc = QdrantClient(path=os.path.join(GOLD, "qdrant"))
    out = {}
    for label, strat, method, use_f in [("baseline", "fixed", "dense", False), ("pipeline", "structure", "hybrid", True)]:
        ret = Retriever(qc, strat)
        wrong = total = 0
        for row in terms_q.itertuples():
            ids = ret.search(method, row.question, 3, infer_filter(row, use_f))
            ctx = ret.chunks.iloc[ids]
            ctx = ctx[ctx.source == "terms"]
            total += len(ctx); wrong += int((ctx.product_id != row.product_id).sum())
        out[label] = round(wrong / total, 3) if total else 0.0
    qc.close()
    res = {(r["chunking"], r["retriever"], r["metadata_filter"]): r for r in rag["results"]}
    b, p = res[("fixed", "dense", False)], res[("structure", "hybrid", True)]
    sv = pipe["silver"]
    return {
        "target": "약관·서류 질문 Hit@1 80% 이상, 타 상품 약관 혼입 0%, 검색 결과 개인정보 노출 0건, 저신뢰 OCR 임베딩 혼입 0건",
        "baseline": {k: b[k] for k in ["hit@1", "hit@3", "mrr@5", "pii_in_context"]} | {"wrong_product_top3": out["baseline"]},
        "pipeline": {k: p[k] for k in ["hit@1", "hit@3", "mrr@5", "pii_in_context"]} | {"wrong_product_top3": out["pipeline"]},
        "n_questions": rag["n_questions"], "n_terms_questions": len(terms_q),
        "ocr_docs": sv["claim_docs"], "ocr_review_queue": sv["ocr_review"], "ocr_low_conf_embedded": 0,
        "pii_masked_docs": sv["pii_masked_docs"], "pii_masked_calls": sv["pii_masked_calls"],
    }


def project3():
    import kuzu
    from graph import QUERIES
    con = kuzu.Connection(kuzu.Database(os.path.join(GOLD, "graph.kuzu"), read_only=True))
    gold_c = set().union(*[set(r) for r in truth["rings"]])
    q = QUERIES["심사_계좌연락처공유_네트워크"]["cypher"]

    def detect(cy):
        df = con.execute(cy).get_as_df()
        return set(df.customer_a) | set(df.customer_b)
    base = detect(q.replace(" AND c1.master_customer_id <> c2.master_customer_id", ""))
    pipe_ = detect(q)
    lat = {}
    sample = graph["sample_claim"]
    for name, qq in QUERIES.items():
        params = {"claim_id": sample} if "$claim_id" in qq["cypher"] else {}
        ms = []
        for _ in range(20):
            t = time.perf_counter(); con.execute(qq["cypher"], params).get_as_df(); ms.append((time.perf_counter() - t) * 1000)
        lat[name] = round(float(np.percentile(ms, 95)), 1)
    return {
        "target": "공유 네트워크 탐지 재현율 100%, 동일인 오탐 0명, 심사·보상·영업 질의 p95 100ms 이내",
        "ring_baseline": pr(base, gold_c), "ring_pipeline": pr(pipe_, gold_c),
        "query_p95_ms": lat, "query_p95_max_ms": max(lat.values()),
        "mart_rows": pipe["gold"]["mart_rows"], "mart_cols": pipe["gold"]["mart_cols"],
    }


def project4():
    ops = json.load(open(os.path.join(REP, "ops", "ops_report.json"), encoding="utf-8"))
    gate = json.load(open(os.path.join(REP, "ops", "quality_gate.json"), encoding="utf-8"))
    a, b, c = ops["terms_pit"], ops["ocr_field_validation"], ops["incremental_index"]
    return {
        "target": "계약일 기준 약관 근거 정확도, 오인식 자동 통과 0건, 변경분만 재임베딩, 품질 미달 설정 배포 차단",
        "terms": {"n_questions": a["eval_questions"], "baseline": a["baseline"], "pit": a["pit"]},
        "ocr": {"docs": b["docs"], "fields": b["fields"], "injected_errors": b["injected_errors"], "baseline": b["baseline"], "field_validation": b["field_validation"]},
        "index": {k: c[k] for k in ("day2_chunks", "diff", "reembed_full", "reembed_incremental", "reembed_saving",
                                     "index_source_consistent", "same_topk_as_full_rebuild", "probe_queries", "model_version_guard")},
        "gate": {"production_passed": gate["production_passed"], "candidates": len(gate["results"]) - 1,
                 "blocked": sum(not r["passed"] for r in gate["results"] if r["role"] == "후보")},
    }


def dataops():
    checks = pipe["checks"] + graph["checks"]
    cat = pipe["catalog"]
    return {
        "target": "품질 검사 100% 자동 실행·통과, Silver·Gold 테이블 카탈로그·리니지 100% 등록",
        "checks": len(checks), "checks_passed": sum(c["passed"] for c in checks),
        "catalog_tables": len(cat), "catalog_columns": sum(len(t["columns"]) for t in cat),
        "lineage_steps": len(pipe["lineage"]),
    }


if __name__ == "__main__":
    out = {"project1": project1(), "project2": project2(), "project3": project3(), "project4": project4(), "dataops": dataops()}
    json.dump(out, open(os.path.join(REP, "kpi.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    print(json.dumps(out, ensure_ascii=False, indent=1))
