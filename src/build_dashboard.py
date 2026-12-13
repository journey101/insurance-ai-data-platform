"""reports/*.json → 결과 대시보드 HTML(단일 파일, 외부 데이터 호출 없음)"""
import json, os, sys

ROOT = sys.argv[1] if len(sys.argv) > 1 else "."
R = lambda n: json.load(open(os.path.join(ROOT, "reports", n), encoding="utf-8"))
p, r, g, gs, k = R("pipeline_report.json"), R("rag_eval.json"), R("graph_report.json"), R("graph_schema.json"), R("kpi.json")
pct = lambda x: f"{x * 100:.1f}%"
k1, k2, k3, ko = k["project1"], k["project2"], k["project3"], k["dataops"]

data = {
    "bronze": p["bronze"], "silver": {k: v for k, v in p["silver"].items()}, "gold": {"vector": p["gold"]["vector"], "mart_rows": p["gold"]["mart_rows"], "mart_cols": p["gold"]["mart_cols"]},
    "checks": p["checks"] + [{"layer": "graph", **c} for c in g["checks"]],
    "lineage": p["lineage"],
    "rag": r["results"], "n_q": r["n_questions"], "by_source": r["by_source"],
    "misses": [q for q in r["per_question"] if q["rank"] != 1],
    "demos": [{k: d[k] for k in ("question", "answer", "citation")} for d in r["demos"]],
    "graph": {"counts": g["counts"], "detect": g["fraud_detection_eval"], "ctx": g["graphrag_context"], "claim": g["sample_claim"],
              "queries": {k: {"purpose": v["purpose"], "cypher": v["cypher"], "rows": v["rows"], "ms": v["ms"], "result": v["result"][:6]} for k, v in g["queries"].items()}},
    "schema": gs,
    "kpi": [
        {"p": "1. 기간계 → 자동 심사 데이터", "m": "사람 검토가 필요한 청구 재현율 (놓치면 잘못 자동 지급)", "b": f"{pct(k1['review_baseline']['recall'])} ({k1['review_baseline']['missed']}건 누락)", "a": pct(k1['review_pipeline']['recall'])},
        {"p": "", "m": "사람 검토 선별 정밀도 (낮으면 불필요한 수작업)", "b": f"{pct(k1['review_baseline']['precision'])} (오탐 {k1['review_baseline']['false_positive']}건)", "a": pct(k1['review_pipeline']['precision'])},
        {"p": "", "m": "자동 처리 가능 청구 비율", "b": pct(k1['straight_through_baseline']), "a": pct(k1['straight_through_pipeline'])},
        {"p": "", "m": "동일인 중복 고객번호 비율", "b": f"{k1['duplicate_customer_rate_before'] * 100:.2f}%", "a": "0%"},
        {"p": "2. 비정형 RAG", "m": "약관·서류 질문 Hit@1 / Hit@3", "b": f"{pct(k2['baseline']['hit@1'])} / {pct(k2['baseline']['hit@3'])}", "a": f"{pct(k2['pipeline']['hit@1'])} / {pct(k2['pipeline']['hit@3'])}"},
        {"p": "", "m": "다른 상품 약관 혼입률 (상위 3건)", "b": pct(k2['baseline']['wrong_product_top3']), "a": pct(k2['pipeline']['wrong_product_top3'])},
        {"p": "", "m": "개인정보 노출 / 저신뢰 OCR 임베딩 혼입", "b": f"{k2['baseline']['pii_in_context']}건 / 미분리", "a": f"{k2['pipeline']['pii_in_context']}건 / 0건 ({k2['ocr_review_queue']}건 검수 큐)"},
        {"p": "3. Graph DB·마트", "m": "공유 네트워크(사기 의심) 탐지 정밀도", "b": f"{pct(k3['ring_baseline']['precision'])} (동일인 {k3['ring_baseline']['false_positive']}명 오탐)", "a": f"{pct(k3['ring_pipeline']['precision'])} (재현율 {pct(k3['ring_pipeline']['recall'])})"},
        {"p": "", "m": "심사·보상·영업 질의 7개 응답시간 p95", "b": "-", "a": f"{k3['query_p95_max_ms']}ms 이하"},
        {"p": "DataOps", "m": "자동 품질 검사 통과 / 카탈로그·리니지", "b": "-", "a": f"{ko['checks_passed']}/{ko['checks']}, 테이블 {ko['catalog_tables']}개·컬럼 {ko['catalog_columns']}개, 리니지 {ko['lineage_steps']}단계"},
    ],
    "tasks": [
        {"task": "실손 24시간 즉시 지급: 35개 검증 규칙을 모두 통과하면 자동 지급, 불리한 판정은 사람이 재심사. 즉시 지급 비율 0.6%→5.1%", "src": "아시아투데이 2026.10", "url": "https://www.asiatoday.co.kr/kn/view.php?key=20261007010001842", "de": "검증 규칙의 입력(사고 당시 계약 상태, 동일인, 중복 청구)을 정확하게", "jd": "기간계 적재 파이프라인, 심사·보상 마트", "proj": "1"},
        {"task": "약관 PDF를 조·항·목 구조와 원문 위치를 살린 AI 데이터로 전환", "src": "데이터넷 2026.11", "url": "https://www.datanet.co.kr/news/articleView.html?idxno=300544", "de": "구조·상품 메타데이터를 살려 다른 상품·조항 근거가 섞이지 않게", "jd": "파싱·청킹·임베딩, Vector DB·RAG 품질", "proj": "2"},
        {"task": "진단서·검사결과지를 OCR과 생성형 AI로 분석하는 AI 의료심사, 사람 심사 비중 약 55% 감소", "src": "한국금융신문 2026.11", "url": "https://www.fntimes.com/html/view.php?ud=202611031651303229efc5ce4ae_18", "de": "저신뢰 판독 결과와 개인정보가 AI 입력에 섞이지 않게", "jd": "OCR·STT 후처리", "proj": "2"},
        {"task": "보험사기방지시스템(IFDS) 조직형 사기 관계도 분석 강화", "src": "아주경제 2026.03", "url": "https://www.ajunews.com/view/20260318092806127", "de": "개인정보 원문 없이, 동일인 오탐 없이 관계 탐지", "jd": "Graph DB 구축", "proj": "3"},
        {"task": "만기·보험금 지급 같은 고객 이벤트로 상담 대상을 고르는 AI 어드바이저", "src": "아시아투데이 2026.10", "url": "https://www.asiatoday.co.kr/kn/view.php?key=20261026010008919", "de": "계약·청구·상담을 같은 고객 기준으로 연결한 마트", "jd": "영업 AI 고객·계약 마트", "proj": "1, 3"},
        {"task": "AI 플랫폼 클라우드 인프라 구축 사업", "src": "보험매일 2025.05", "url": "https://www.fins.co.kr/news/articleView.html?idxno=104283", "de": "적재·품질·카탈로그를 사람 손 없이 반복 실행", "jd": "DataOps", "proj": "전체"},
    ],
    "limits": [
        {"p": "1", "lim": "문제 케이스를 직접 주입해 100%는 규칙 검증 수준, 일 배치 스냅샷이라 소급 변경 미반영", "next": "CDC 증분 적재(AWS DMS, Debezium), Databricks Lakeflow Declarative Pipelines AUTO CDC(SCD Type 2), Delta Lake·Apache Iceberg time travel"},
        {"p": "1", "lim": "동일인 판단이 주민번호 가명키 정확 일치에만 의존", "next": "확률적 레코드 연결 Fellegi–Sunter(1969), Splink, AWS Entity Resolution"},
        {"p": "1·DataOps", "lim": "검증 규칙이 코드에 흩어짐", "next": "선언형 품질 규칙 Deequ(Schelter et al., VLDB 2018), AWS Glue Data Quality, Databricks expectations"},
        {"p": "2", "lim": "OCR·STT는 엔진 응답 형식의 샘플", "next": "Amazon Textract Layout, LayoutLMv3(Huang et al., 2022), Whisper(Radford et al., 2022) + pyannote.audio 화자 분리"},
        {"p": "2", "lim": "LSA 임베딩이 일상 표현 ↔ 약관 용어 차이에 약함", "next": "BGE-M3(Chen et al., 2024), ColBERT(Khattab & Zaharia, 2020)·cross-encoder 재순위, 보험 용어 동의어 사전"},
        {"p": "2", "lim": "평가 질문 63개가 약관에 맞춰져 쉽고, LLM 답변은 미평가", "next": "실제 상담 질문 평가셋, RAGAS(Es et al., 2023) 근거 충실도 평가, Amazon Bedrock Knowledge Bases·Databricks Mosaic AI Vector Search"},
        {"p": "3", "lim": "주입 패턴만 규칙 질의로 탐지", "next": "Louvain 커뮤니티 탐지(Blondel et al., 2008), PC-GNN(Liu et al., WWW 2021), Neo4j GDS·Amazon Neptune Analytics"},
        {"p": "3", "lim": "청구 단위 통합 조회를 LLM 근거로 넣는 효과 미측정, 마트 피처가 현재 시점 집계", "next": "GraphRAG(Edge et al., 2024), 피처 스토어 point-in-time 조인(Databricks Feature Engineering, SageMaker Feature Store)"},
        {"p": "DataOps", "lim": "자체 JSON 리니지·카탈로그", "next": "OpenLineage, Databricks Unity Catalog, AWS Glue Data Catalog·Amazon DataZone, Airflow·Step Functions 실패 알림"},
    ],
    "career": [
        {"jd": "기간계·정보계 데이터 AI 플랫폼 적재 ETL/ELT", "work": "망분리 환경 ERP·LMS 원천 수집 파이프라인 신규 구축(네트워크 초기 세팅→S3→가공→BI), 설정 기반 PK 증분 적재 공통 모듈, 10만 행 분할·8회 Retry·재개 (킥오프 이후 기획·개발·운영 실무 100% 본인)", "metric": "해당 수집 적재 실패 0건, 병렬 처리 시간 약 1/3", "proj": "Bronze 적재 메타데이터(매니페스트)·중복 격리, 기간계 레거시 코드 표준화·계약 상태 이력 Point-in-Time 조인"},
        {"jd": "AWS 기반 Medallion 데이터 구조", "work": "Bronze(ODS)·Silver(RAW)·Gold(SERV) 687개 테이블 모델링·운영, Spark on EKS·MWAA Airflow·GitLab CI/CD (작업 계획부터 실무 100% 본인)", "metric": "처리시간 31.25%·메모리 11.64%·S3 71.30% 절감, 단건 4→1시간", "proj": "Bronze→Silver→Gold Parquet"},
        {"jd": "심사·보상·영업 AI용 고객·계약 데이터 마트", "work": "PoC 학습 ROC-AUC 0.9 수준 대비 실제 추론 ROC-AUC 0.5 수준 원인을 feature drift로 진단, KS 검정으로 drift 신호가 적은 특성을 모델별로 선택해 특성·입력 쿼리 재개발, 계약·결제·학습·상담 데이터로 약 100여 개 속성의 월 배치 마트, 고객별 순위·상위 1·3·5·10% 여부·SHAP 기여 변수를 서빙 데이터로 CRM 영업 조직 제공 (5개 모델 중 3개 담당: 학습 데이터 기획·특성·모델 코드·서빙 데이터)", "metric": "담당 모델 실제 추론 ROC-AUC 0.5→0.8, PR-AUC 0.06→0.14", "proj": "동일인 통합 고객번호 기준 고객·계약 마트, 자동 심사 제외 청구 플래그"},
        {"jd": "데이터 카탈로그·품질 모니터링 자동화(DataOps)", "work": "Job Checker·ETL Validator 공통 검증, 테이블별 파일 수 로그, OpenMetadata 리니지(GitLab 배포 자동 반영), Glue Data Catalog, Grafana·Loki 실패 알림 (리니지·메타데이터 모니터링 기획·실무 100% 본인)", "metric": "조인 0건 근본 원인 규명·원천 이력 복원", "proj": "자동 품질 검사 53개, 카탈로그·리니지·가명처리 기록 리포트"},
        {"jd": "현업과 데이터 표준·정의", "work": "6개 사업단 경영지표 공통 구조·원천 매핑 문서화, 영업 CRM 대상자 정의 합의, 전사 지표 정의서(Metric Dictionary) (스터닝: 데이터 엔지니어 1명, 실무 100% 본인)", "metric": "결제 전환율 4%p·결제 건수 10% 개선 기여", "proj": "그래프 데이터 사전(노드 12·관계 16)"},
        {"jd": "망분리 등 금융 규제·보안 요건", "work": "개발·보안팀과 망분리 통신 경로·접속 권한 조율 후 수집 환경 구축", "metric": "-", "proj": "HMAC-SHA256 가명처리·키 분리 보관·고유식별정보 마스킹, 검색 결과 PII 0건"},
        {"jd": "비정형 처리·Vector DB·Graph DB·RAG 품질", "work": "상담사 메모 텍스트에서 최근 3개월 2회 이상 부재·거절 관련 표현을 정규식으로 찾아 영업 제외 대상 정의, 거절 이후 재체험 의사가 기록된 회원은 재포함하는 쿼리 개발. 파싱·임베딩·Vector/Graph DB는 개인 프로젝트로 보완", "metric": "비정형 텍스트를 영업 대상자 기준으로 정형화", "proj": "RAG Hit@1 30%→83%, Graph DB 노드 2,575·관계 6,506"},
    ],
}
tpl = open(os.path.join(os.path.dirname(__file__), "dashboard_template.html"), encoding="utf-8").read()
out = tpl.replace("/*DATA*/null", json.dumps(data, ensure_ascii=False).replace("</", "<\\/"))
open(os.path.join(ROOT, "reports", "dashboard.html"), "w", encoding="utf-8").write(out)
print("ok", len(out))
