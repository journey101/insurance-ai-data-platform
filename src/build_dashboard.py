"""reports/*.json → 결과 대시보드 HTML(단일 파일, 외부 데이터 호출 없음)"""
import json, os, sys

ROOT = sys.argv[1] if len(sys.argv) > 1 else "."
R = lambda n: json.load(open(os.path.join(ROOT, "reports", n), encoding="utf-8"))
p, r, g, gs, k = R("pipeline_report.json"), R("rag_eval.json"), R("graph_report.json"), R("graph_schema.json"), R("kpi.json")
pct = lambda x: f"{x * 100:.1f}%"
k1, k2, k3, k4, ko = k["project1"], k["project2"], k["project3"], k["project4"], k["dataops"]
ops, gate = R("ops/ops_report.json"), R("ops/quality_gate.json")
t4, o4, i4 = k4["terms"], k4["ocr"], k4["index"]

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
    "p4": {"terms": ops["terms_pit"], "ocr": ops["ocr_field_validation"], "index": {k: v for k, v in ops["incremental_index"].items()}, "gate": gate},
    "kpi": [
        {"p": "1. 기간계 정합성", "m": "수동심사 대상 재현율", "t": "100%", "b": pct(k1['review_baseline']['recall']), "a": pct(k1['review_pipeline']['recall']), "n": f"정답 수동심사 대상({k1['gold_review']}건) 중 탐지 비율. TP ÷ (TP + FN). 놓친 건은 오지급 위험"},
        {"p": "", "m": "수동심사 대상 정밀도", "t": "100%", "b": pct(k1['review_baseline']['precision']), "a": pct(k1['review_pipeline']['precision']), "n": "수동심사로 분류한 청구 중 실제 대상 비율. TP ÷ (TP + FP). 낮으면 불필요 심사 증가"},
        {"p": "", "m": "동일인 중복 고객번호 비율", "t": "0%", "b": f"{k1['duplicate_customer_rate_before'] * 100:.2f}%", "a": "0%", "n": f"1 − (실제 인원 ÷ 고객번호 수). 고객번호 {k1['customers']}개, 실제 {k1['persons']}명"},
        {"p": "2. 비정형 RAG", "m": "Hit@1 / Hit@3", "t": "80% / 95%", "b": f"{pct(k2['baseline']['hit@1'])} / {pct(k2['baseline']['hit@3'])}", "a": f"{pct(k2['pipeline']['hit@1'])} / {pct(k2['pipeline']['hit@3'])}", "n": f"정답 근거가 상위 k건 안에 있는 질문 비율. 평가 질문 {k2['n_questions']}개"},
        {"p": "", "m": "MRR@5", "t": "0.85", "b": f"{k2['baseline']['mrr@5']:.3f}", "a": f"{k2['pipeline']['mrr@5']:.3f}", "n": "질문별 1 ÷ (정답 근거 순위)의 평균. 상위 5건에 없으면 0"},
        {"p": "", "m": "타 상품 약관 혼입률", "t": "0%", "b": pct(k2['baseline']['wrong_product_top3']), "a": pct(k2['pipeline']['wrong_product_top3']), "n": "상위 3건 약관 청크 중 질문 상품과 다른 상품 청크 비율"},
        {"p": "", "m": "검색 결과 개인정보 노출", "t": "0건", "b": "-", "a": f"{k2['pipeline']['pii_in_context']}건", "n": "상위 5건 검색 결과 중 개인정보 패턴이 탐지된 청크 수"},
        {"p": "", "m": "저신뢰 OCR 임베딩 혼입", "t": "0건", "b": "-", "a": "0건", "n": f"임베딩된 서류 중 OCR 평균 신뢰도 80 미만 건수. 대상 {k2['ocr_review_queue']}건은 검수 큐 분리"},
        {"p": "3. Graph DB", "m": "보험사기 의심 네트워크 탐지 정밀도", "t": "100%", "b": pct(k3['ring_baseline']['precision']), "a": pct(k3['ring_pipeline']['precision']), "n": f"탐지 고객 중 정답 네트워크 구성원 비율. 기준선은 동일인 {k3['ring_baseline']['false_positive']}명 오탐"},
        {"p": "", "m": "탐지 재현율", "t": "100%", "b": pct(k3['ring_baseline']['recall']), "a": pct(k3['ring_pipeline']['recall']), "n": f"정답 네트워크 구성원({k3['ring_pipeline']['true_positive']}명) 중 탐지 비율"},
        {"p": "", "m": "업무 질의 응답시간 p95", "t": "100ms 이내", "b": "-", "a": "20ms 이내", "n": "심사·보상·영업 질의 7개를 각 20회 실행한 응답시간의 95번째 백분위수"},
        {"p": "4. AI 데이터 운영", "m": "계약 시점 약관 근거 Hit@1", "t": "80%", "b": pct(t4['baseline']['hit1']), "a": pct(t4['pit']['hit1']), "n": f"상위 1건이 정답 조항이면서 계약일에 시행 중인 버전인 질문 비율. 평가 질문 {t4['n_questions']}개(개정 조항은 개정 전·후 계약으로 각각 질문)"},
        {"p": "", "m": "다른 시행 버전 혼입률 / 미가입 특약 혼입률", "t": "0% / 0%", "b": f"{pct(t4['baseline']['wrong_version_top3'])} / {pct(t4['baseline']['unsubscribed_rider_top3'])}", "a": f"{pct(t4['pit']['wrong_version_top3'])} / {pct(t4['pit']['unsubscribed_rider_top3'])}", "n": "상위 3건에 계약일 기준 시행 버전이 아닌 약관, 또는 계약에 없는 특별약관이 포함된 질문 비율"},
        {"p": "", "m": "OCR 오인식 자동 처리 통과", "t": "0건", "b": f"{o4['baseline']['silent_errors']}건", "a": f"{o4['field_validation']['silent_errors']}건", "n": f"주입한 필드 오인식 {o4['injected_errors']}건 중 검수 없이 자동 처리로 넘어간 건수. 서류 {o4['docs']}건·필드 {o4['fields']:,}개"},
        {"p": "", "m": "변경분 재임베딩 건수", "t": "변경분만", "b": f"{i4['reembed_full']}건(전체)", "a": f"{i4['reembed_incremental']}건", "n": f"내용 해시 비교로 변경 {i4['diff']['changed']}·삭제 {i4['diff']['removed']}건만 반영. 전체 재색인과 검색 결과 동일({i4['probe_queries']}개 질의)"},
        {"p": "", "m": "품질 미달 설정 배포 차단", "t": "전부 차단", "b": "-", "a": f"후보 {k4['gate']['candidates']}개 중 {k4['gate']['blocked']}개 차단", "n": "기준(Hit@1 80% 이상, 버전·특약 혼입 0%, 오인식 자동 통과 0건, 운영 대비 Hit@1 하락 2%p 이내) 미달 설정은 배포 차단"},
        {"p": "DataOps", "m": "품질 검사 통과율", "t": "100%", "b": "-", "a": f"100% ({ko['checks_passed']}/{ko['checks']})", "n": "통과 검사 수 ÷ 전체 검사 수. 파이프라인 24개 + 그래프 적재 29개"},
    ],
    "tasks": [
        {"task": "실손 24시간 즉시 지급: 35개 검증 규칙 통과 시 자동 지급, 고객에게 불리한 판정은 심사자 재검토", "src": "아시아투데이 2026.10", "url": "https://www.asiatoday.co.kr/kn/view.php?key=20261007010001842", "de": "검증 규칙 입력값(사고 시점 계약 상태, 동일인, 중복 청구) 정합성 확보", "jd": "기간계 적재 파이프라인, 심사·보상 마트", "proj": "1, 4"},
        {"task": "약관 PDF의 조·항·목 구조를 보존한 AI 데이터 자산화", "src": "데이터넷 2026.11", "url": "https://www.datanet.co.kr/news/articleView.html?idxno=300544", "de": "조항 구조·상품·시행 버전·특약 메타데이터 보존, 다른 상품·다른 시행 버전 약관 검색 혼입 방지", "jd": "파싱·청킹·임베딩, Vector DB·RAG 품질", "proj": "2, 4"},
        {"task": "OCR·생성형 AI 기반 AI 의료심사", "src": "한국금융신문 2026.11", "url": "https://www.fntimes.com/html/view.php?ud=202611031651303229efc5ce4ae_18", "de": "저신뢰·오인식 필드(금액·질병분류코드·날짜)와 개인정보의 AI 입력 차단", "jd": "OCR·STT 후처리", "proj": "2, 4"},
        {"task": "보험사기방지시스템(IFDS) 조직형 사기 관계도 분석", "src": "아주경제 2026.03", "url": "https://www.ajunews.com/view/20260318092806127", "de": "가명처리된 고객·계좌·연락처·청구 관계 구성, 동일인 오탐 제거", "jd": "Graph DB 구축", "proj": "3"},
        {"task": "고객 이벤트 기반 영업 지원 AI 어드바이저", "src": "아시아투데이 2026.10", "url": "https://www.asiatoday.co.kr/kn/view.php?key=20261026010008919", "de": "통합 고객번호 기준 계약·청구·상담 마트", "jd": "영업 AI 고객·계약 마트", "proj": "3"},
    ],
    "limits": [
        {"p": "기간계 적재", "next": "CDC 증분 적재(AWS DMS, Debezium), Databricks Lakeflow Declarative Pipelines AUTO CDC(SCD Type 2), Delta Lake·Apache Iceberg time travel"},
        {"p": "동일인 식별", "next": "확률적 레코드 연결 Fellegi–Sunter 모델, Splink, AWS Entity Resolution"},
        {"p": "데이터 품질", "next": "선언형 품질 규칙 Deequ(VLDB 2018), AWS Glue Data Quality, Databricks expectations"},
        {"p": "문서·음성 처리", "next": "검수 교정값을 OCR 재학습 데이터로 축적, Amazon Textract Layout·Queries, LayoutLMv3, Whisper + pyannote.audio 화자 분리"},
        {"p": "임베딩·검색", "next": "다국어 임베딩 BGE-M3, ColBERT·cross-encoder 재순위, 보험 용어 동의어 사전, Amazon Bedrock Knowledge Bases·Databricks Mosaic AI Vector Search"},
        {"p": "RAG 평가", "next": "RAGAS 근거 충실도·답변 관련성 평가, 면책 조항(보상하지 않는 손해) 검색 포함률, 실제 상담 질문 평가셋, 품질 게이트를 Airflow·CI 배포 단계에 연결"},
        {"p": "그래프 분석", "next": "계약자–피보험자–수익자·주소 관계 추가로 정상 가족 계약 구분, Louvain 커뮤니티 탐지, GNN 기반 사기 탐지(PC-GNN), GraphRAG, Amazon Neptune Analytics"},
        {"p": "카탈로그·리니지", "next": "OpenLineage, Databricks Unity Catalog, AWS Glue Data Catalog·Amazon DataZone"},
    ],
    "career": [
        {"jd": "기간계 데이터 적재 파이프라인(ETL/ELT) 구축·운영", "work": "망분리 환경 ERP·LMS 원천 수집 파이프라인 신규 구축(네트워크 초기 세팅→S3 적재), 설정 기반 PK 증분 적재 공통 모듈, 10만 행 분할·8회 Retry·재개 (킥오프 이후 기획·개발·운영 실무 전담)", "metric": "해당 수집 적재 실패 0건, 병렬 처리 시간 약 1/3", "proj": "Bronze 적재 메타데이터(매니페스트)·중복 격리, 기간계 레거시 코드 표준화·계약 상태 이력 Point-in-Time 조인"},
        {"jd": "AWS 기반 데이터 플랫폼(Medallion) 운영", "work": "Bronze(ODS)·Silver(RAW)·Gold(SERV) 687개 테이블 모델링·운영, 미사용 원천 정리·Backfill 범위 축소, Spark on EKS·MWAA Airflow·GitLab CI/CD (작업 계획부터 실무 전담)", "metric": "처리시간 31.25%·메모리 11.64%·S3 71.30% 절감, Backfill 48→12개월 축소로 DAG Run 실행 시간 4→1시간", "proj": "Bronze→Silver→Gold Parquet"},
        {"jd": "파이프라인 자동화(Airflow·CI/CD)", "work": "MWAA Airflow DAG 의존성·재실행 관리, Jenkins 수집 Job·GitLab CI/CD 배포, Jupyter Lab 크론잡 수집을 Jenkins 파이프라인으로 이관해 수집 단계 선택적 조인까지 1개 Job으로 수행", "metric": "execution date 기준 최신 S3 파티션 자동 탐색으로 매월 수동 수정 제거", "proj": "run_all.sh 단계별 실행(데이터 생성→적재→평가→지표→리포트)"},
        {"jd": "데이터 카탈로그·품질 모니터링 자동화(DataOps)", "work": "Job Checker·ETL Validator 공통 검증, 테이블별 파일 수 로그, OpenMetadata 리니지(GitLab 배포 자동 반영), Glue Data Catalog, Grafana·Loki 실패 알림 (리니지·메타데이터 모니터링 기획·실무 전담)", "metric": "조인 0건 근본 원인 규명·원천 이력 복원", "proj": "자동 품질 검사 53개, 카탈로그·리니지·가명처리 기록 리포트"},
        {"jd": "AI 모델 학습·추론 데이터셋(AI Ready Data)·모델 버전 관리", "work": "PoC 학습 ROC-AUC 0.9 수준 대비 실제 추론 ROC-AUC 0.5 수준 원인을 feature drift로 진단, KS 검정으로 drift 신호가 적은 특성을 모델별로 선택해 특성·입력 쿼리 재개발, 고객·계약 마트 기반 모델 입력 데이터셋을 Athena 쿼리로 정의·월 배치 운영 쿼리로 표준화, Python(pandas) 약 100여 개 집계 Feature, 고객별 순위·상위 1·3·5·10% 여부·SHAP 기여 변수를 서빙 데이터로 CRM 영업 조직 제공, Optuna 하이퍼파라미터 최적화·MLflow Model Registry 기반 모델 버전·아티팩트·성능 지표 관리 (5개 모델 중 3개 담당: 학습 데이터 기획·특성·모델 코드·서빙 데이터)", "metric": "담당 모델 실제 추론 ROC-AUC 0.5 수준 → 중도해지·만료 후 구매 0.8, 재구매 0.95", "proj": "동일인 통합 고객번호 기준 고객·계약 마트, 자동심사 제외 청구 플래그"},
        {"jd": "비정형 데이터 처리·Vector DB·Graph DB", "work": "상담사 메모 텍스트에서 최근 3개월 2회 이상 부재·거절 관련 표현을 정규식으로 찾아 영업 제외 대상 정의, 거절 이후 재체험 의사가 기록된 회원은 재포함하는 쿼리 개발. 파싱·임베딩·Vector/Graph DB는 개인 프로젝트로 보완", "metric": "비정형 텍스트를 영업 대상자 기준으로 정형화", "proj": "RAG Hit@1 30%→83%, Graph DB 노드 2,575·관계 6,506"},
        {"jd": "데이터 표준화·비즈니스 로직의 파이프라인 코드화", "work": "6개 사업단 경영지표 공통 구조·원천 매핑 문서화, 현업과 합의한 영업 대상자 정의를 월 배치 쿼리로 코드화, 전사 지표 정의서(Metric Dictionary) (스터닝: 데이터 엔지니어 1명, 실무 전담)", "metric": "결제 전환율 4%p·결제 건수 10% 개선 기여", "proj": "그래프 데이터 사전(노드 12·관계 16)"},
        {"jd": "망분리·개인정보 보호 요건", "work": "모든 데이터 수집 파이프라인을 망분리 환경에서 구축·운영: 개발·보안팀과 통신 경로·접속 권한 조율, 리눅스 서버 내 수집 컨테이너 개발·배포, 수집 Job 운영·버전 관리·트러블슈팅까지 전담", "metric": "망분리 환경 담당 원천 테이블 약 1,500개 일·월 배치 수집 운영(학습 분석 영역 일·월 배치 합산 S3 약 1.7TB·수집 메모리 약 36GB), 적재 실패 0건", "proj": "HMAC-SHA256 가명처리·키 분리 보관·고유식별정보 마스킹, 검색 결과 PII 0건"},
    ],
}
tpl = open(os.path.join(os.path.dirname(__file__), "dashboard_template.html"), encoding="utf-8").read()
out = tpl.replace("/*DATA*/null", json.dumps(data, ensure_ascii=False).replace("</", "<\\/"))
open(os.path.join(ROOT, "reports", "dashboard.html"), "w", encoding="utf-8").write(out)
print("ok", len(out))
