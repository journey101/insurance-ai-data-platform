"""Silver 데이터 → 사례 검색 페이지(search.html, 단일 파일, 외부 데이터 호출 없음)

- 약관·청구서류·상담 검색: 구조 기반 청크(개인정보 마스킹 완료)를 BM25(문자 bigram)로 브라우저에서 검색
- 청구 사례 조회: 청구 1건의 계약·담보·약관·서류·상담, 사고일 기준 계약 상태, 자동심사 제외 사유, 계좌 공유 여부
"""
import json, os, sys

import pandas as pd

ROOT = sys.argv[1] if len(sys.argv) > 1 else "."
SILVER = os.path.join(ROOT, "data", "silver")
S = {n: pd.read_parquet(os.path.join(SILVER, f"{n}.parquet")) for n in
     ["chunks_structure", "claims", "calls", "claim_docs", "policies", "policy_coverages", "coverages", "products",
      "terms_articles", "customers"]}
cases = json.load(open(os.path.join(ROOT, "data", "raw", "eval", "core_issue_cases.json"), encoding="utf-8"))

nz = lambda v: None if pd.isna(v) else v
chunks = [[r.chunk_id, r.source, nz(r.product_id), nz(r.claim_id), r.text] for r in S["chunks_structure"].itertuples()]

prod = S["products"].set_index("product_id").name.to_dict()
cov = S["coverages"].set_index("coverage_id")
pol = S["policies"].set_index("policy_id")
si = {(r.policy_id, r.coverage_id): int(r.sum_insured) for r in S["policy_coverages"].itertuples()}
terms = S["terms_articles"]
cust = S["customers"].set_index("customer_id")
share = S["customers"].groupby("account_hash").master_customer_id.nunique()
FLAG = {"flag_not_in_force": "사고일 기준 계약 효력 없음(실효·해지)", "flag_before_start": "보장개시 전 사고",
        "flag_report_before_accident": "접수일 < 사고일(입력 오류 의심)", "flag_coverage_missing": "청구 담보가 계약에 없음",
        "flag_duplicate": "동일 사고 중복 청구"}
dup_of = {d: o for o, d in cases["duplicate_claim"]}


def article(coverage_id):
    c = cov.loc[coverage_id]
    t = terms[(terms.product_id == c.product_id) & terms.article.map(lambda a: c["name"].replace("Ⅰ", "") in a.replace("Ⅰ", ""))]
    return None if t.empty else {"title": t.iloc[0].article, "text": t.iloc[0].text}


claims = {}
for k in S["claims"].itertuples():
    p = pol.loc[k.policy_id]
    docs = S["claim_docs"][S["claim_docs"].claim_id == k.claim_id]
    calls = S["calls"][S["calls"].ref_claim_id == k.claim_id]
    c = cust.loc[k.customer_id]
    claims[k.claim_id] = {
        "customer": k.customer_id, "master": c.master_customer_id, "region": c.region,
        "shared": int(share.get(c.account_hash, 1)) - 1,
        "policy": k.policy_id, "product": prod[p.product_id], "start": p.start_date, "end": p.end_date,
        "status_now": p.status, "status_at_accident": k.pit_policy_status,
        "coverage": cov.loc[k.coverage_id]["name"], "sum_insured": si.get((k.policy_id, k.coverage_id)),
        "accident": k.accident_date, "report": k.report_date, "hospital": k.hospital, "amount": int(k.claim_amount),
        "claim_status": k.status, "excluded": bool(k.review_excluded),
        # 기준선: 같은 검증 규칙을 기간계 현재 스냅샷(현재 계약 상태·보장 시작일)으로 판정 (src/kpi.py와 동일)
        "baseline_excluded": bool(p.status != "유지" or k.accident_date < p.start_date or k.flag_report_before_accident
                                  or k.flag_coverage_missing or k.flag_duplicate),
        "reasons": [v for f, v in FLAG.items() if getattr(k, f)] + ([f"원 청구 {dup_of[k.claim_id]}"] if k.claim_id in dup_of else []),
        "article": article(k.coverage_id),
        "docs": [{"type": d.doc_type, "conf": round(float(d.ocr_mean_conf), 1), "review": bool(d.needs_human_review), "text": d.text}
                 for d in docs.itertuples()],
        "calls": [{"date": str(x.call_date), "intent": x.intent} for x in calls.itertuples()],
    }

base_fp = next(i for i, v in claims.items() if v["baseline_excluded"] and not v["excluded"])
ring_claim = next(i for i, v in claims.items() if v["customer"] in cases["rings"][0])
examples = {
    # product: 상담·심사 중인 계약의 상품 코드(질문 밖의 업무 컨텍스트, README의 메타데이터 필터 가정과 동일)
    "questions": [{"q": "음주운전 사고도 자차 보상이 되나요?", "product": "P-AUTO"},
                  {"q": "실손 청구할 때 진단서가 꼭 필요한가요?", "product": "P-HLTH"},
                  {"q": "화재로 집에 못 살게 되면 숙박비를 받을 수 있나요?", "product": "P-HOME"},
                  {"q": "청구 CL00005의 진단 병명과 질병분류코드는?", "product": ""},
                  {"q": "보험금 지급이 늦어진다는 불만 상담 사례", "product": ""},
                  {"q": "아랫집에 누수 피해를 줬을 때 보상되나요?", "product": "P-HOME"}],
    "claims": [
        {"id": "CL00004", "label": "정상 청구"},
        {"id": cases["lapse_accident"][0], "label": "실효 기간 중 사고"},
        {"id": cases["duplicate_claim"][0][1], "label": "중복 청구"},
        {"id": cases["accident_before_start"][0], "label": "보장개시 전 사고"},
        {"id": cases["report_before_accident"][0], "label": "접수일 오류"},
        {"id": base_fp, "label": "사고 후 만기·해지 (기준선 오탐)"},
        {"id": ring_claim, "label": "지급계좌 공유 고객"},
    ],
}
kpi = json.load(open(os.path.join(ROOT, "reports", "kpi.json"), encoding="utf-8"))
data = {"chunks": chunks, "claims": claims, "examples": examples, "kpi": kpi,
        "products": {k: v for k, v in prod.items()}}
tpl = open(os.path.join(os.path.dirname(__file__), "search_template.html"), encoding="utf-8").read()
out = tpl.replace("/*DATA*/null", json.dumps(data, ensure_ascii=False).replace("</", "<\\/"))
open(os.path.join(ROOT, "reports", "search.html"), "w", encoding="utf-8").write(out)
print("ok", len(out), "chunks", len(chunks), "claims", len(claims))
