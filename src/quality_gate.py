"""D. RAG·OCR 데이터 품질 게이트

설정을 바꾸기 전(검색 방식, 메타데이터 필터, OCR 검증 규칙)에 같은 평가셋으로 지표를 다시 재고
config/quality_gate.json 기준과 직전 운영 지표 대비 하락 폭을 확인한다.
- 후보 설정이 기준에 못 미치면 배포 차단으로 기록
- 운영 설정이 기준에 못 미치면 종료 코드 1 → run_all.sh 실패(배포 파이프라인 중단)

    python src/quality_gate.py .
"""
import json, os, shutil, sys

import pandas as pd
from qdrant_client import QdrantClient

sys.path.insert(0, os.path.dirname(__file__))
import ops  # noqa: E402

ROOT = sys.argv[1] if len(sys.argv) > 1 else "."
CFG = json.load(open(os.path.join(ROOT, "config", "quality_gate.json"), encoding="utf-8"))
PREV = os.path.join(ROOT, "reports", "ops", "quality_gate.json")


def evaluate(cfg, qc, terms, ev, ocr):
    idx = ops.TermsIndex(terms, qc, name=f"gate_{cfg['method']}_{cfg['filter']}_{cfg['ocr']}", method=cfg["method"])
    m, _ = ops.eval_terms(idx, ev, cfg["filter"])
    o = ocr["field_validation" if cfg["ocr"] == "field" else "baseline"]
    return {"terms_hit1": m["hit1"], "terms_wrong_version_top3": m["wrong_version_top3"],
            "terms_unsubscribed_rider_top3": m["unsubscribed_rider_top3"], "ocr_silent_errors": o["silent_errors"],
            "index_source_consistent": ocr["index_source_consistent"]}


def judge(m, th, ref=None):
    fails = []
    if m["terms_hit1"] < th["terms_hit1_min"]:
        fails.append(f"약관 Hit@1 {m['terms_hit1']:.1%} < {th['terms_hit1_min']:.0%}")
    if m["terms_wrong_version_top3"] > th["terms_wrong_version_top3_max"]:
        fails.append(f"다른 시행 버전 혼입 {m['terms_wrong_version_top3']:.1%}")
    if m["terms_unsubscribed_rider_top3"] > th["terms_unsubscribed_rider_top3_max"]:
        fails.append(f"미가입 특약 혼입 {m['terms_unsubscribed_rider_top3']:.1%}")
    if m["ocr_silent_errors"] > th["ocr_silent_errors_max"]:
        fails.append(f"OCR 오인식 자동 통과 {m['ocr_silent_errors']}건")
    if m["index_source_consistent"] is not th["index_source_consistent"]:
        fails.append("색인–원천 불일치")
    if ref and m["terms_hit1"] < ref["terms_hit1"] - th["regression_tolerance"]:
        fails.append(f"운영 대비 Hit@1 하락 {ref['terms_hit1'] - m['terms_hit1']:.1%}p")
    return fails


def main():
    work = os.path.join(ROOT, "data", "gold", "ops", "gate_qdrant")
    shutil.rmtree(work, ignore_errors=True)
    qc = QdrantClient(path=work)
    terms = ops.parse_terms_versions()
    ev = pd.read_csv(os.path.join(ops.RAW, "eval_terms_pit.csv"), dtype=str).fillna("")
    rep = json.load(open(os.path.join(ROOT, "reports", "ops", "ops_report.json"), encoding="utf-8"))
    ocr = {**rep["ocr_field_validation"], "index_source_consistent": rep["incremental_index"]["index_source_consistent"]}
    th = CFG["thresholds"]
    prod = evaluate(CFG["production"], qc, terms, ev, ocr)
    prod_fail = judge(prod, th)
    rows = [{"name": CFG["production"]["name"], "role": "운영", "metrics": prod, "passed": not prod_fail, "reasons": prod_fail}]
    for c in CFG["candidates"]:
        m = evaluate(c, qc, terms, ev, ocr)
        f = judge(m, th, prod)
        rows.append({"name": c["name"], "role": "후보", "metrics": m, "passed": not f, "reasons": f,
                     "decision": "배포 가능" if not f else "배포 차단"})
    qc.close()
    out = {"thresholds": th, "results": rows, "production_passed": not prod_fail}
    json.dump(out, open(PREV, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    for r in rows:
        print(("통과 " if r["passed"] else "차단 ") + r["name"], "; ".join(r["reasons"]))
    if prod_fail:
        sys.exit("운영 설정이 품질 게이트를 통과하지 못했습니다: " + "; ".join(prod_fail))


if __name__ == "__main__":
    main()
