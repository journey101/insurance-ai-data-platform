"""고객–계약–상담 관계 Graph DB (Kùzu, Cypher)

손해보험 심사·보상·영업 AI가 함께 쓰는 관계 데이터 모델을 정의하고, Silver 계층 데이터로 적재한 뒤
업무별 질의를 실행한다. 노드·관계 정의(데이터 사전)는 GRAPH_SCHEMA에 있고 reports/graph_schema.json으로 내보낸다.
"""
import json, os, re, shutil, sys, time

import kuzu
import pandas as pd

ROOT = sys.argv[1] if len(sys.argv) > 1 else "."
SILVER = os.path.join(ROOT, "data", "silver")
GDB = os.path.join(ROOT, "data", "gold", "graph.kuzu")

GRAPH_SCHEMA = {
    "nodes": [
        {"label": "Customer", "key": "customer_id", "props": "master_customer_id(동일인 통합 고객번호), region, join_date", "source": "기간계 고객", "use": "모든 질의의 중심. 원문 개인정보는 넣지 않음"},
        {"label": "Policy", "key": "policy_id", "props": "status, start_date, end_date, premium_monthly", "source": "기간계 계약", "use": "보장 범위·유지 상태 판단"},
        {"label": "Product", "key": "product_id", "props": "name, line", "source": "기간계 상품", "use": "상품군(자동차·장기·일반)별 분석"},
        {"label": "Coverage", "key": "coverage_id", "props": "name", "source": "기간계 담보", "use": "청구 담보와 약관 조항 연결"},
        {"label": "TermsArticle", "key": "article_id", "props": "product_id, title, text", "source": "약관 PDF 파싱", "use": "보상 판단 근거(GraphRAG 컨텍스트)"},
        {"label": "Agent", "key": "agent_id", "props": "channel, region", "source": "기간계 판매채널", "use": "영업 AI: 설계사별 기회 고객"},
        {"label": "Claim", "key": "claim_id", "props": "accident_date, report_lag_days, amount, status, pit_policy_status(사고일 기준 계약 상태), review_excluded", "source": "기간계 사고·보상·계약 상태 이력", "use": "심사·보상 AI 대상"},
        {"label": "Hospital", "key": "name", "props": "-", "source": "청구 데이터", "use": "의료기관 집중도(사기 의심)"},
        {"label": "Account", "key": "account_hash", "props": "-", "source": "고객·지급계좌(HMAC 가명값)", "use": "계좌 공유 네트워크 탐지"},
        {"label": "Phone", "key": "phone_hash", "props": "-", "source": "고객 연락처(HMAC 가명값)", "use": "연락처 공유 네트워크 탐지"},
        {"label": "Consultation", "key": "call_id", "props": "call_date, intent, duration_sec", "source": "콜센터 녹취 STT", "use": "고객 의도(불만·해지·추가가입) 신호"},
        {"label": "Document", "key": "doc_id", "props": "doc_type, ocr_conf, needs_review", "source": "청구서류 OCR", "use": "서류 완비·검수 필요 여부"},
    ],
    "edges": [
        {"type": "HOLDS", "from": "Customer", "to": "Policy", "props": "-", "meaning": "고객이 계약을 보유"},
        {"type": "OF_PRODUCT", "from": "Policy", "to": "Product", "props": "-", "meaning": "계약의 상품"},
        {"type": "HAS_COVERAGE", "from": "Policy", "to": "Coverage", "props": "sum_insured", "meaning": "계약에 가입된 담보와 가입금액"},
        {"type": "DEFINED_IN", "from": "Coverage", "to": "TermsArticle", "props": "-", "meaning": "담보를 정의한 약관 조항"},
        {"type": "SOLD_BY", "from": "Policy", "to": "Agent", "props": "-", "meaning": "모집 설계사·채널"},
        {"type": "FILED", "from": "Customer", "to": "Claim", "props": "-", "meaning": "고객의 보험금 청구"},
        {"type": "UNDER_POLICY", "from": "Claim", "to": "Policy", "props": "-", "meaning": "청구 대상 계약"},
        {"type": "CLAIMS_COVERAGE", "from": "Claim", "to": "Coverage", "props": "-", "meaning": "청구 담보"},
        {"type": "TREATED_AT", "from": "Claim", "to": "Hospital", "props": "-", "meaning": "치료 의료기관"},
        {"type": "PAID_TO", "from": "Claim", "to": "Account", "props": "-", "meaning": "보험금 지급 계좌"},
        {"type": "USES_ACCOUNT", "from": "Customer", "to": "Account", "props": "-", "meaning": "고객 등록 계좌"},
        {"type": "USES_PHONE", "from": "Customer", "to": "Phone", "props": "-", "meaning": "고객 등록 연락처"},
        {"type": "CALLED", "from": "Customer", "to": "Consultation", "props": "-", "meaning": "고객 상담 이력"},
        {"type": "ABOUT_CLAIM", "from": "Consultation", "to": "Claim", "props": "-", "meaning": "상담에서 언급된 청구(STT에서 추출)"},
        {"type": "ABOUT_POLICY", "from": "Consultation", "to": "Policy", "props": "-", "meaning": "상담에서 언급된 계약(STT에서 추출)"},
        {"type": "EVIDENCES", "from": "Document", "to": "Claim", "props": "-", "meaning": "청구를 뒷받침하는 서류"},
    ],
}

DDL = """
CREATE NODE TABLE Customer(customer_id STRING, master_customer_id STRING, region STRING, join_date STRING, PRIMARY KEY(customer_id));
CREATE NODE TABLE Policy(policy_id STRING, status STRING, start_date STRING, end_date STRING, premium_monthly INT64, PRIMARY KEY(policy_id));
CREATE NODE TABLE Product(product_id STRING, name STRING, line STRING, PRIMARY KEY(product_id));
CREATE NODE TABLE Coverage(coverage_id STRING, name STRING, PRIMARY KEY(coverage_id));
CREATE NODE TABLE TermsArticle(article_id STRING, product_id STRING, title STRING, text STRING, PRIMARY KEY(article_id));
CREATE NODE TABLE Agent(agent_id STRING, channel STRING, region STRING, PRIMARY KEY(agent_id));
CREATE NODE TABLE Claim(claim_id STRING, accident_date STRING, report_lag_days INT64, amount INT64, status STRING, pit_policy_status STRING, review_excluded BOOLEAN, PRIMARY KEY(claim_id));
CREATE NODE TABLE Hospital(name STRING, PRIMARY KEY(name));
CREATE NODE TABLE Account(account_hash STRING, PRIMARY KEY(account_hash));
CREATE NODE TABLE Phone(phone_hash STRING, PRIMARY KEY(phone_hash));
CREATE NODE TABLE Consultation(call_id STRING, call_date STRING, intent STRING, duration_sec DOUBLE, PRIMARY KEY(call_id));
CREATE NODE TABLE Document(doc_id STRING, doc_type STRING, ocr_conf DOUBLE, needs_review BOOLEAN, PRIMARY KEY(doc_id));
CREATE REL TABLE HOLDS(FROM Customer TO Policy);
CREATE REL TABLE OF_PRODUCT(FROM Policy TO Product);
CREATE REL TABLE HAS_COVERAGE(FROM Policy TO Coverage, sum_insured INT64);
CREATE REL TABLE DEFINED_IN(FROM Coverage TO TermsArticle);
CREATE REL TABLE SOLD_BY(FROM Policy TO Agent);
CREATE REL TABLE FILED(FROM Customer TO Claim);
CREATE REL TABLE UNDER_POLICY(FROM Claim TO Policy);
CREATE REL TABLE CLAIMS_COVERAGE(FROM Claim TO Coverage);
CREATE REL TABLE TREATED_AT(FROM Claim TO Hospital);
CREATE REL TABLE PAID_TO(FROM Claim TO Account);
CREATE REL TABLE USES_ACCOUNT(FROM Customer TO Account);
CREATE REL TABLE USES_PHONE(FROM Customer TO Phone);
CREATE REL TABLE CALLED(FROM Customer TO Consultation);
CREATE REL TABLE ABOUT_CLAIM(FROM Consultation TO Claim);
CREATE REL TABLE ABOUT_POLICY(FROM Consultation TO Policy);
CREATE REL TABLE EVIDENCES(FROM Document TO Claim);
"""

QUERIES = {
    "심사_계좌연락처공유_네트워크": {
        "purpose": "서로 다른 고객이 같은 지급계좌·연락처를 공유하면서 청구한 네트워크(보험사기 의심) 탐지",
        "cypher": """
MATCH (c1:Customer)-[:USES_ACCOUNT|USES_PHONE]->(x)<-[:USES_ACCOUNT|USES_PHONE]-(c2:Customer)
WHERE c1.customer_id < c2.customer_id AND c1.master_customer_id <> c2.master_customer_id
WITH c1, c2, COUNT(DISTINCT x) AS n_shared
OPTIONAL MATCH (c1)-[:FILED]->(k1:Claim)
WITH c1, c2, n_shared, COUNT(k1) AS claims_a, SUM(k1.amount) AS amt_a
OPTIONAL MATCH (c2)-[:FILED]->(k2:Claim)
WITH c1, c2, n_shared, claims_a, amt_a, COUNT(k2) AS claims_b, SUM(k2.amount) AS amt_b
WHERE claims_a + claims_b > 0
RETURN c1.customer_id AS customer_a, c2.customer_id AS customer_b, n_shared AS shared_identifiers,
       claims_a + claims_b AS claims, COALESCE(amt_a, 0) + COALESCE(amt_b, 0) AS amount
ORDER BY shared_identifiers DESC, claims DESC"""},
    "심사_공유네트워크_의료기관집중": {
        "purpose": "계좌를 공유하는 서로 다른 고객이 모두 같은 의료기관에서 청구했는지 확인(한쪽만 청구한 가족 계좌 등록자는 제외)",
        "cypher": """
MATCH (c1:Customer)-[:USES_ACCOUNT]->(a:Account)<-[:USES_ACCOUNT]-(c2:Customer)
WHERE c1.customer_id < c2.customer_id
MATCH (c1)-[:FILED]->(k1:Claim)-[:TREATED_AT]->(h:Hospital)<-[:TREATED_AT]-(k2:Claim)<-[:FILED]-(c2)
RETURN SUBSTRING(a.account_hash, 1, 8) AS account, h.name AS hospital, c1.customer_id AS customer_a, c2.customer_id AS customer_b,
       COUNT(DISTINCT k1) + COUNT(DISTINCT k2) AS claims
ORDER BY claims DESC LIMIT 10"""},
    "보상_청구단위_통합조회": {
        "purpose": "보상 담당자·보상 AI가 청구 1건을 판단할 때 필요한 계약·담보·약관·서류·상담을 한 번에 조회(GraphRAG 컨텍스트)",
        "cypher": """
MATCH (cu:Customer)-[:FILED]->(k:Claim {claim_id: $claim_id})-[:UNDER_POLICY]->(p:Policy)-[:OF_PRODUCT]->(pr:Product)
MATCH (k)-[:CLAIMS_COVERAGE]->(cv:Coverage)
OPTIONAL MATCH (p)-[hc:HAS_COVERAGE]->(cv)
OPTIONAL MATCH (cv)-[:DEFINED_IN]->(t:TermsArticle)
OPTIONAL MATCH (d:Document)-[:EVIDENCES]->(k)
OPTIONAL MATCH (cs:Consultation)-[:ABOUT_CLAIM]->(k)
RETURN cu.customer_id AS customer, k.claim_id AS claim, k.status AS claim_status, k.amount AS amount, k.report_lag_days AS report_lag,
       p.policy_id AS policy, p.status AS policy_status, pr.name AS product, cv.name AS coverage, hc.sum_insured AS sum_insured,
       t.title AS terms_article, COLLECT(DISTINCT d.doc_type) AS documents, COLLECT(DISTINCT cs.intent) AS consult_intents"""},
    "보상_담보미가입_청구": {
        "purpose": "청구 담보가 계약에 없거나, 사고일 기준(Point-in-Time) 계약 상태가 유지가 아닌 청구(자동 심사 제외 대상) 탐지. 현재 계약 상태로 보면 실효 후 부활한 계약을 놓치고 사고 후 만기된 계약을 잘못 잡는다",
        "cypher": """
MATCH (k:Claim)-[:UNDER_POLICY]->(p:Policy), (k)-[:CLAIMS_COVERAGE]->(cv:Coverage)
OPTIONAL MATCH (p)-[hc:HAS_COVERAGE]->(cv)
WITH k, p, cv, hc
WHERE hc IS NULL OR k.pit_policy_status <> '유지'
RETURN k.claim_id AS claim, p.policy_id AS policy, k.pit_policy_status AS status_at_accident, p.status AS status_now, cv.name AS coverage, hc IS NULL AS coverage_missing
ORDER BY claim LIMIT 20"""},
    "보상_서류미비_청구": {
        "purpose": "진행 중 청구 중 필수 서류가 없거나 OCR 검수 대기 서류만 있는 청구(보상 무인화 대상 제외)",
        "cypher": """
MATCH (k:Claim) WHERE k.status IN ['접수', '심사중']
OPTIONAL MATCH (d:Document)-[:EVIDENCES]->(k)
WITH k, COUNT(d) AS n_docs, SUM(CASE WHEN d.needs_review THEN 1 ELSE 0 END) AS n_review
WHERE n_docs = 0 OR n_review > 0
RETURN k.claim_id AS claim, k.status AS status, n_docs, n_review ORDER BY n_review DESC, claim LIMIT 20"""},
    "영업_추가가입의도_미보유상품": {
        "purpose": "상담에서 추가가입 의도를 보였지만 장기(건강) 상품이 없는 고객을 모집 설계사별로 연결(영업 AI 기회 리스트)",
        "cypher": """
MATCH (cu:Customer)-[:CALLED]->(cs:Consultation {intent: '추가가입'})
MATCH (cu)-[:HOLDS]->(p:Policy {status: '유지'})-[:SOLD_BY]->(ag:Agent)
WHERE NOT EXISTS { MATCH (cu)-[:HOLDS]->(:Policy {status: '유지'})-[:OF_PRODUCT]->(:Product {line: '장기'}) }
RETURN ag.agent_id AS agent, ag.channel AS channel, COUNT(DISTINCT cu) AS target_customers, COLLECT(DISTINCT cu.customer_id)[1:6] AS sample
ORDER BY target_customers DESC LIMIT 10"""},
    "영업_이탈위험_고객": {
        "purpose": "해지 문의나 불만 상담이 있고 최근 부지급 청구가 있는 유지 계약 고객(리텐션 대상)",
        "cypher": """
MATCH (cu:Customer)-[:CALLED]->(cs:Consultation)
WHERE cs.intent IN ['해지문의', '불만']
MATCH (cu)-[:HOLDS]->(p:Policy {status: '유지'})
OPTIONAL MATCH (cu)-[:FILED]->(k:Claim {status: '부지급'})
WITH cu, COUNT(DISTINCT cs) AS risk_calls, COUNT(DISTINCT k) AS denied_claims, SUM(DISTINCT p.premium_monthly) AS premium
WHERE risk_calls >= 1
RETURN cu.customer_id AS customer, risk_calls, denied_claims, premium
ORDER BY denied_claims DESC, risk_calls DESC, premium DESC LIMIT 15"""},
}


def df_rows(res):
    return res.get_as_df() if hasattr(res, "get_as_df") else pd.DataFrame(res)


def main():
    t0 = time.time()
    if os.path.exists(GDB):
        shutil.rmtree(GDB) if os.path.isdir(GDB) else os.remove(GDB)
    db = kuzu.Database(GDB)
    con = kuzu.Connection(db)
    for stmt in [s.strip() for s in DDL.split(";") if s.strip()]:
        con.execute(stmt)
    S = {n: pd.read_parquet(os.path.join(SILVER, f"{n}.parquet")) for n in
         ["customers", "policies", "products", "coverages", "policy_coverages", "agents", "claims", "calls", "claim_docs", "terms_articles"]}
    cl = S["claims"].copy()
    cl["report_lag_days"] = (pd.to_datetime(cl.report_date) - pd.to_datetime(cl.accident_date)).dt.days
    terms = S["terms_articles"].assign(article_id=lambda d: d.product_id + "|" + d.article, title=lambda d: d.article)
    hosp = pd.DataFrame({"name": cl.hospital.unique()})
    acc = pd.DataFrame({"account_hash": pd.concat([S["customers"].account_hash, cl.payee_account_hash]).unique()})
    ph = pd.DataFrame({"phone_hash": S["customers"].phone_hash.unique()})
    docs = S["claim_docs"][S["claim_docs"].claim_id.notna()]

    node_frames = {
        "Customer": S["customers"][["customer_id", "master_customer_id", "region", "join_date"]],
        "Policy": S["policies"][["policy_id", "status", "start_date", "end_date", "premium_monthly"]],
        "Product": S["products"][["product_id", "name", "line"]],
        "Coverage": S["coverages"][["coverage_id", "name"]],
        "TermsArticle": terms[["article_id", "product_id", "title", "text"]],
        "Agent": S["agents"][["agent_id", "channel", "region"]],
        "Claim": cl[["claim_id", "accident_date", "report_lag_days", "claim_amount", "status", "pit_policy_status", "review_excluded"]].rename(columns={"claim_amount": "amount"}),
        "Hospital": hosp, "Account": acc, "Phone": ph,
        "Consultation": S["calls"][["call_id", "call_date", "intent", "duration_sec"]],
        "Document": docs[["doc_id", "doc_type", "ocr_mean_conf", "needs_human_review"]].rename(columns={"ocr_mean_conf": "ocr_conf", "needs_human_review": "needs_review"}),
    }
    # 담보 → 약관 조항 매핑: 담보명이 조항 제목에 포함되면 연결
    cov_terms = []
    for c in S["coverages"].itertuples():
        for t in terms[terms.product_id == c.product_id].itertuples():
            if c.name.replace("Ⅰ", "") in t.title.replace("Ⅰ", ""):
                cov_terms.append((c.coverage_id, t.article_id))
    calls = S["calls"]
    edge_frames = {
        "HOLDS": S["policies"][["customer_id", "policy_id"]],
        "OF_PRODUCT": S["policies"][["policy_id", "product_id"]],
        "HAS_COVERAGE": S["policy_coverages"][["policy_id", "coverage_id", "sum_insured"]],
        "DEFINED_IN": pd.DataFrame(cov_terms, columns=["coverage_id", "article_id"]),
        "SOLD_BY": S["policies"][["policy_id", "agent_id"]],
        "FILED": cl[["customer_id", "claim_id"]],
        "UNDER_POLICY": cl[["claim_id", "policy_id"]],
        "CLAIMS_COVERAGE": cl[["claim_id", "coverage_id"]],
        "TREATED_AT": cl[["claim_id", "hospital"]],
        "PAID_TO": cl[["claim_id", "payee_account_hash"]],
        "USES_ACCOUNT": S["customers"][["customer_id", "account_hash"]],
        "USES_PHONE": S["customers"][["customer_id", "phone_hash"]],
        "CALLED": calls[["customer_id", "call_id"]],
        "ABOUT_CLAIM": calls[calls.ref_claim_id.notna()][["call_id", "ref_claim_id"]],
        "ABOUT_POLICY": calls[calls.ref_policy_id.notna()][["call_id", "ref_policy_id"]],
        "EVIDENCES": docs[["doc_id", "claim_id"]],
    }
    counts = {"nodes": {}, "edges": {}}
    stage = os.path.join(ROOT, "data", "gold", "_graph_stage"); os.makedirs(stage, exist_ok=True)

    def copy(table, df):
        path = os.path.join(stage, f"{table}.parquet")
        df.reset_index(drop=True).to_parquet(path, index=False)
        con.execute(f"COPY {table} FROM '{path}'")
        return len(df)
    for label, df in node_frames.items():
        counts["nodes"][label] = copy(label, df)
    for typ, df in edge_frames.items():
        counts["edges"][typ] = copy(typ, df)
    shutil.rmtree(stage)
    load_sec = round(time.time() - t0, 2)

    # 적재 검증: 그래프 건수 = 원천 건수
    checks = []
    for label, n in counts["nodes"].items():
        g = con.execute(f"MATCH (n:{label}) RETURN COUNT(n)").get_next()[0]
        checks.append({"check": f"{label} 노드 수 일치", "passed": g == n, "detail": f"{g}/{n}"})
    for typ, n in counts["edges"].items():
        g = con.execute(f"MATCH ()-[r:{typ}]->() RETURN COUNT(r)").get_next()[0]
        checks.append({"check": f"{typ} 관계 수 일치", "passed": g == n, "detail": f"{g}/{n}"})
    orphan_claim = con.execute("MATCH (k:Claim) WHERE NOT EXISTS { MATCH (k)-[:UNDER_POLICY]->(:Policy) } RETURN COUNT(k)").get_next()[0]
    checks.append({"check": "계약 없는 청구 0건", "passed": orphan_claim == 0, "detail": f"{orphan_claim}건"})

    results = {}
    talked = set(calls.ref_claim_id.dropna())
    sample_claim = cl[cl.coverage_id.str.startswith("CV-H") & cl.claim_id.isin(talked)].claim_id.sort_values().iloc[0]
    for name, q in QUERIES.items():
        params = {"claim_id": sample_claim} if "$claim_id" in q["cypher"] else {}
        t1 = time.time()
        df = con.execute(q["cypher"], params).get_as_df()
        results[name] = {"purpose": q["purpose"], "cypher": q["cypher"].strip(), "params": params, "rows": len(df),
                         "ms": round((time.time() - t1) * 1000, 1), "result": json.loads(df.head(15).to_json(orient="records", force_ascii=False))}
    # 주입된 공유 네트워크(정답)와 비교: 계좌를 2명 이상이 공유하는 고객 그룹 = 정답 링
    # 정답은 생성 단계에서 주입한 공유 네트워크. 동일인 중복 고객번호(같은 계좌)는 사기 네트워크가 아니므로 정답에서 빠진다
    injected = json.load(open(os.path.join(ROOT, "data", "raw", "eval", "core_issue_cases.json"), encoding="utf-8"))
    truth = {frozenset(r) for r in injected["rings"]}
    found_pairs = pd.DataFrame(results["심사_계좌연락처공유_네트워크"]["result"])
    full = con.execute(QUERIES["심사_계좌연락처공유_네트워크"]["cypher"]).get_as_df()
    found_customers = set(full.customer_a) | set(full.customer_b)
    truth_customers = set().union(*truth) if truth else set()
    detect = {"injected_rings": len(truth), "ring_customers": len(truth_customers),
              "flagged_customers": len(found_customers & truth_customers),
              "recall": round(len(found_customers & truth_customers) / max(1, len(truth_customers)), 3),
              "false_positive_customers": len(found_customers - truth_customers),
              "note": "청구가 있는 고객 쌍만 반환하므로 청구 이력 없는 링 구성원은 제외될 수 있음"}
    del found_pairs
    # 보상 GraphRAG 컨텍스트 문장 생성
    r = results["보상_청구단위_통합조회"]["result"]
    ctx = None
    if r:
        x = r[0]
        art = terms[terms.article_id == f"{S['policies'].set_index('policy_id').loc[x['policy'], 'product_id']}|{x['terms_article']}"]
        ctx = (f"청구 {x['claim']}({x['claim_status']}, {x['amount']:,}원, 사고 후 {x['report_lag']}일 접수)는 계약 {x['policy']}({x['product']}, {x['policy_status']})의 "
               f"{x['coverage']} 담보(가입금액 {x['sum_insured']:,}원) 청구입니다. 제출 서류: {', '.join(x['documents'] or []) or '없음'}. "
               f"관련 상담: {', '.join(x['consult_intents'] or []) or '없음'}. 근거 약관 {x['terms_article']}: {art.text.iloc[0] if len(art) else '-'}")
    os.makedirs(os.path.join(ROOT, "reports"), exist_ok=True)
    json.dump(GRAPH_SCHEMA, open(os.path.join(ROOT, "reports", "graph_schema.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    with open(os.path.join(ROOT, "reports", "graph_schema.cypher"), "w", encoding="utf-8") as f:
        f.write(DDL.strip() + "\n")
    out = {"counts": counts, "load_sec": load_sec, "checks": checks, "queries": results, "fraud_detection_eval": detect, "graphrag_context": ctx,
           "sample_claim": sample_claim}
    json.dump(out, open(os.path.join(ROOT, "reports", "graph_report.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1, default=str)
    print(json.dumps({"nodes": sum(counts["nodes"].values()), "edges": sum(counts["edges"].values()), "load_sec": load_sec,
                      "checks": f"{sum(c['passed'] for c in checks)}/{len(checks)}", "detect": detect}, ensure_ascii=False))
    for n, v in results.items():
        print(n, v["rows"], "rows", v["ms"], "ms", json.dumps(v["result"][:2], ensure_ascii=False)[:300])
    print(ctx)


if __name__ == "__main__":
    main()
