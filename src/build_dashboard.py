"""reports/*.json → 결과 대시보드 HTML(단일 파일, 외부 데이터 호출 없음)"""
import json, os, sys

ROOT = sys.argv[1] if len(sys.argv) > 1 else "."
R = lambda n: json.load(open(os.path.join(ROOT, "reports", n), encoding="utf-8"))
p, r, g, gs = R("pipeline_report.json"), R("rag_eval.json"), R("graph_report.json"), R("graph_schema.json")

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
    "career": [
        {"jd": "기간계·정보계 데이터 AI 플랫폼 적재 ETL/ELT", "work": "망분리 환경 ERP·LMS 원천 수집 파이프라인 신규 구축(네트워크 초기 세팅→S3→가공→BI), 설정 기반 PK 증분 적재 공통 모듈, 10만 행 분할·8회 Retry·재개 (킥오프 이후 기획·개발·운영 실무 100% 본인)", "metric": "해당 수집 적재 실패 0건, 병렬 처리 시간 약 1/3", "proj": "Bronze 적재 메타데이터(매니페스트)·중복 격리, 기간계 레거시 코드 표준화·계약 상태 이력 Point-in-Time 조인"},
        {"jd": "AWS 기반 Medallion 데이터 구조", "work": "Bronze(ODS)·Silver(RAW)·Gold(SERV) 687개 테이블 모델링·운영, Spark on EKS·MWAA Airflow·GitLab CI/CD (작업 계획부터 실무 100% 본인)", "metric": "처리시간 31.25%·메모리 11.64%·S3 71.30% 절감, 단건 4→1시간", "proj": "Bronze→Silver→Gold Parquet"},
        {"jd": "심사·보상·영업 AI용 고객·계약 데이터 마트", "work": "PoC 학습 ROC-AUC 0.9 수준 대비 실제 추론 ROC-AUC 0.5 수준 원인을 feature drift로 진단, KS 검정으로 drift 신호가 적은 특성을 모델별로 선택해 특성·입력 쿼리 재개발, 계약·결제·학습·상담 데이터로 약 100여 개 속성의 월 배치 마트, 고객별 순위·상위 1·3·5·10% 여부·SHAP 기여 변수를 서빙 데이터로 CRM 영업 조직 제공 (5개 모델 중 3개 담당: 학습 데이터 기획·특성·모델 코드·서빙 데이터)", "metric": "담당 모델 실제 추론 ROC-AUC 0.5→0.8, PR-AUC 0.06→0.14", "proj": "동일인 통합 고객번호 기준 고객·계약 마트, 자동 심사 제외 청구 플래그"},
        {"jd": "데이터 카탈로그·품질 모니터링 자동화(DataOps)", "work": "Job Checker·ETL Validator 공통 검증, 테이블별 파일 수 로그, OpenMetadata 리니지(GitLab 배포 자동 반영), Glue Data Catalog, Grafana·Loki 실패 알림 (리니지·메타데이터 모니터링 기획·실무 100% 본인)", "metric": "조인 0건 근본 원인 규명·원천 이력 복원", "proj": "자동 품질 검사 47개, 리니지·가명처리 기록 리포트"},
        {"jd": "현업과 데이터 표준·정의", "work": "6개 사업단 경영지표 공통 구조·원천 매핑 문서화, 영업 CRM 대상자 정의 합의, 전사 지표 정의서(Metric Dictionary) (스터닝: 데이터 엔지니어 1명, 실무 100% 본인)", "metric": "결제 전환율 4%p·결제 건수 10% 개선 기여", "proj": "그래프 데이터 사전(노드 12·관계 16)"},
        {"jd": "망분리 등 금융 규제·보안 요건", "work": "개발·보안팀과 망분리 통신 경로·접속 권한 조율 후 수집 환경 구축", "metric": "-", "proj": "HMAC-SHA256 가명처리·키 분리 보관·고유식별정보 마스킹, 검색 결과 PII 0건"},
        {"jd": "비정형 처리·Vector DB·Graph DB·RAG 품질", "work": "상담사 메모 텍스트에서 최근 3개월 2회 이상 부재·거절 관련 표현을 정규식으로 찾아 영업 제외 대상 정의, 거절 이후 재체험 의사가 기록된 회원은 재포함하는 쿼리 개발. 파싱·임베딩·Vector/Graph DB는 개인 프로젝트로 보완", "metric": "비정형 텍스트를 영업 대상자 기준으로 정형화", "proj": "RAG Hit@1 30%→83%, Graph DB 노드 2,541·관계 6,376"},
    ],
}
tpl = open(os.path.join(os.path.dirname(__file__), "dashboard_template.html"), encoding="utf-8").read()
out = tpl.replace("/*DATA*/null", json.dumps(data, ensure_ascii=False).replace("</", "<\\/"))
open(os.path.join(ROOT, "reports", "dashboard.html"), "w", encoding="utf-8").write(out)
print("ok", len(out))
