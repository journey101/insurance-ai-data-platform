"""손해보험 샘플 데이터 생성기 (모든 데이터는 가상의 합성 데이터)

생성물 (data/raw/)
- core/   : 기간계 정형 데이터 CSV (고객·계약·계약 상태 이력·상품·담보·설계사·사고/보상 청구·코드 마스터)
            기간계 운영에서 실제로 자주 나오는 데이터 문제를 일부러 넣는다(inject_core_issues 참고).
- terms/  : 상품 약관 PDF (조항 구조)
- ocr/    : 청구 서류(진단서·진료비 영수증·사고경위서) OCR 결과 JSON (AWS Textract 응답과 비슷한 LINE/KEY_VALUE 형식)
- stt/    : 콜센터 상담 녹취 STT 결과 JSON (AWS Transcribe 응답과 비슷한 화자 분리 세그먼트 형식)
- eval/   : RAG 평가용 질문-정답 근거 세트, 주입한 기간계 문제 케이스 정답(core_issue_cases.json)

실제 OCR·STT 엔진 대신 엔진 응답 형식의 샘플을 만들고, 이 프로젝트는 그 이후의 후처리·적재·검색을 다룬다.
"""
import csv, json, os, random, sys
from datetime import date, timedelta

from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

# 약관 PDF용 한글 TrueType 폰트: KR_FONT_PATH 환경변수 → OS별 기본 경로 순서로 찾는다
FONT_CANDIDATES = [
    "/usr/share/fonts/truetype/nanum/NanumGothic.ttf",          # Linux(fonts-nanum)
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",             # Linux(fonts-wqy-zenhei)
    "/System/Library/Fonts/Supplemental/AppleGothic.ttf",       # macOS
    "/Library/Fonts/NanumGothic.ttf",                           # macOS(나눔고딕 설치 시)
    "C:/Windows/Fonts/malgun.ttf",                              # Windows(맑은 고딕)
]


def korean_font():
    for path in [os.environ.get("KR_FONT_PATH")] + FONT_CANDIDATES:
        if path and os.path.exists(path):
            return path
    sys.exit("한글 TrueType 폰트를 찾지 못했습니다. KR_FONT_PATH 환경변수에 .ttf 경로를 지정하세요.")

SEED = 42
rnd = random.Random(SEED)
ROOT = sys.argv[1] if len(sys.argv) > 1 else "data/raw"

SURNAMES = list("김이박최정강조윤장임한오서신권황안송류홍")
GIVEN = ["민준", "서연", "도윤", "지우", "하준", "서윤", "예준", "하은", "지호", "수아", "현우", "지민", "준서", "채원", "건우", "유진", "우진", "다은", "선우", "소윤"]
REGIONS = ["서울", "경기", "인천", "부산", "대구", "대전", "광주", "울산", "강원", "충북", "충남", "전북", "전남", "경북", "경남", "제주"]
HOSPITALS = ["한빛정형외과", "새봄내과", "푸른한방병원", "중앙대학병원", "늘봄재활의학과", "바른척추병원", "서울연합의원", "행복치과"]
CHANNELS = ["전속설계사", "GA", "다이렉트(CM)", "TM", "방카슈랑스"]

PRODUCTS = [
    {"product_id": "P-AUTO", "name": "개인용 자동차보험", "line": "자동차",
     "coverages": [("CV-A1", "대인배상Ⅰ"), ("CV-A2", "대물배상"), ("CV-A3", "자기신체사고"), ("CV-A4", "자기차량손해"), ("CV-A5", "긴급출동서비스")]},
    {"product_id": "P-HLTH", "name": "무배당 건강보험(실손)", "line": "장기",
     "coverages": [("CV-H1", "상해입원의료비"), ("CV-H2", "질병통원의료비"), ("CV-H3", "암진단비"), ("CV-H4", "수술비")]},
    {"product_id": "P-HOME", "name": "주택화재보험", "line": "일반",
     "coverages": [("CV-F1", "화재손해"), ("CV-F2", "임시거주비"), ("CV-F3", "가족일상생활배상책임")]},
]

# 약관 조항: (조항 제목, 본문, 평가 질문 목록)
TERMS = {
    "P-AUTO": [
        ("제3조(대인배상Ⅰ)", "회사는 피보험자가 피보험자동차의 운행으로 다른 사람을 죽게 하거나 다치게 하여 자동차손해배상보장법에 따라 손해배상책임을 짐으로써 입은 손해를 보상합니다. 보상한도는 자동차손해배상보장법 시행령에서 정한 금액으로 합니다.",
         ["다른 사람을 다치게 한 교통사고는 어떤 담보에서 보상하나요?", "대인배상 1의 보상 한도는 어떻게 정해지나요?"]),
        ("제8조(대물배상)", "회사는 피보험자가 피보험자동차를 소유, 사용, 관리하는 동안에 생긴 사고로 다른 사람의 재물을 없애거나 훼손하여 법률상 손해배상책임을 짐으로써 입은 손해를 보상합니다. 보험가입금액을 한도로 합니다.",
         ["상대방 차량을 망가뜨렸을 때 보상하는 담보는?", "남의 재물을 훼손한 손해는 얼마까지 보상되나요?"]),
        ("제14조(자기신체사고)", "회사는 피보험자가 피보험자동차를 소유, 사용, 관리하는 동안에 생긴 피보험자동차의 사고로 죽거나 다친 때 그로 인한 손해를 보상합니다. 상해등급별 한도 내에서 실제 치료비를 지급합니다.",
         ["내가 운전하다 다쳤을 때 치료비를 받을 수 있나요?", "자기신체사고 치료비는 어떤 기준으로 지급되나요?"]),
        ("제20조(자기차량손해)", "회사는 피보험자동차에 직접적으로 생긴 손해를 보험가입금액 한도 내에서 보상합니다. 다만 보험증권에 기재된 자기부담금을 공제한 금액을 지급합니다.",
         ["내 차 수리비도 보상되나요?", "자차 보상 시 자기부담금은 어떻게 처리되나요?"]),
        ("제23조(보상하지 않는 손해)", "회사는 보험계약자 또는 피보험자의 고의로 인한 손해, 무면허운전 또는 음주운전 중 생긴 사고로 인한 자기차량손해, 전쟁·혁명·내란 등으로 생긴 손해는 보상하지 않습니다.",
         ["음주운전 사고도 자차 보상이 되나요?", "고의로 낸 사고는 보상받을 수 있나요?"]),
        ("제31조(사고발생 시 의무)", "보험계약자 또는 피보험자는 사고가 생긴 것을 안 때에는 지체 없이 사고 일시, 장소, 상황과 피해자 및 가해자의 인적사항을 회사에 알려야 합니다. 정당한 이유 없이 알리지 않은 경우 늘어난 손해는 보상하지 않습니다.",
         ["사고가 나면 보험사에 언제까지 알려야 하나요?", "사고 통지를 늦게 하면 어떤 불이익이 있나요?"]),
        ("제35조(보험금의 청구)", "피보험자는 보험금 청구서, 손해액을 증명하는 서류, 사고 증명서류를 제출하여 보험금을 청구합니다. 회사는 서류를 접수한 날부터 7일 이내에 보험금을 지급합니다.",
         ["자동차보험금 청구에 필요한 서류는?", "보험금은 서류 접수 후 며칠 안에 지급되나요?"]),
        ("제42조(긴급출동서비스)", "회사는 피보험자동차가 운행 중 고장으로 운행이 불가능한 경우 긴급견인, 배터리 충전, 비상급유, 타이어 교체 서비스를 연 6회 한도로 제공합니다.",
         ["배터리가 방전되면 무료 출동이 되나요?", "긴급출동 서비스는 1년에 몇 번까지 쓸 수 있나요?"]),
    ],
    "P-HLTH": [
        ("제3조(상해입원의료비)", "회사는 피보험자가 상해로 병원에 입원하여 치료를 받은 경우 입원실료, 입원제비용, 수술비를 합한 금액에서 자기부담금 20%를 공제한 금액을 보상합니다.",
         ["다쳐서 입원하면 실손에서 얼마나 보상되나요?", "상해 입원 시 자기부담금 비율은?"]),
        ("제4조(질병통원의료비)", "회사는 피보험자가 질병으로 병원에 통원하여 치료를 받은 경우 방문 1회당 공제금액을 차감한 금액을 통원 1회당 20만원 한도로 보상합니다.",
         ["감기로 병원 다닌 비용도 청구할 수 있나요?", "통원 치료비 1회 한도는 얼마인가요?"]),
        ("제7조(암진단비)", "회사는 피보험자가 보험기간 중 암보장개시일 이후에 암으로 진단 확정된 경우 가입금액을 암진단비로 지급합니다. 암보장개시일은 계약일부터 90일이 지난 날의 다음날로 합니다.",
         ["가입하고 바로 암 진단을 받으면 진단비가 나오나요?", "암보장개시일은 언제부터인가요?"]),
        ("제9조(수술비)", "회사는 피보험자가 질병 또는 상해로 그 치료를 직접적인 목적으로 수술을 받은 경우 수술 1회당 수술비를 지급합니다. 동시에 두 종류 이상의 수술을 받은 경우 가장 높은 금액 하나만 지급합니다.",
         ["수술을 두 개 동시에 받으면 수술비가 두 번 나오나요?", "수술비는 수술 1회당 어떻게 지급되나요?"]),
        ("제12조(보상하지 않는 사항)", "회사는 미용 목적의 성형수술, 치과 보철, 건강검진, 예방접종, 비만 치료 등으로 인한 의료비는 보상하지 않습니다.",
         ["쌍꺼풀 수술비도 실손으로 청구되나요?", "건강검진 비용은 보상 대상인가요?"]),
        ("제15조(계약 전 알릴 의무)", "계약자 또는 피보험자는 청약할 때 청약서에서 질문한 사항에 대하여 알고 있는 사실을 반드시 사실대로 알려야 합니다. 이를 위반한 경우 회사는 계약을 해지하거나 보장을 제한할 수 있습니다.",
         ["가입할 때 병력을 숨기면 어떻게 되나요?", "고지의무를 위반하면 계약이 해지될 수 있나요?"]),
        ("제19조(보험금 청구서류)", "보험금 청구 시 진단서, 진료비 영수증, 진료비 세부내역서, 입퇴원확인서를 제출합니다. 청구금액 100만원 이하는 진료비 영수증과 세부내역서로 갈음할 수 있습니다.",
         ["실손 청구할 때 진단서가 꼭 필요한가요?", "소액 청구에 필요한 서류는?"]),
        ("제22조(계약의 갱신)", "이 계약은 1년마다 갱신되며 갱신 시 보험료는 연령 증가와 위험률 변동에 따라 달라질 수 있습니다. 회사는 갱신 15일 전까지 변경 내용을 안내합니다.",
         ["실손보험 갱신하면 보험료가 오르나요?", "갱신 안내는 언제 받나요?"]),
    ],
    "P-HOME": [
        ("제3조(화재손해)", "회사는 보험의 목적에 화재, 벼락, 폭발로 생긴 손해를 보험가입금액 한도 내에서 보상합니다. 화재 진압 과정에서 생긴 소방손해와 피난손해도 포함합니다.",
         ["불 끄다가 물에 젖은 가구도 보상되나요?", "벼락으로 생긴 손해도 화재보험에서 보상하나요?"]),
        ("제5조(임시거주비)", "회사는 보험의 목적인 주택이 화재로 거주할 수 없게 된 경우 임시거주비를 1일 10만원, 최대 30일 한도로 지급합니다.",
         ["화재로 집에 못 살게 되면 숙박비를 받을 수 있나요?", "임시거주비는 며칠까지 나오나요?"]),
        ("제7조(가족일상생활배상책임)", "회사는 피보험자와 가족이 일상생활 중 우연한 사고로 타인의 신체나 재물에 손해를 입혀 법률상 배상책임을 부담한 경우 자기부담금 2만원을 공제하고 보상합니다.",
         ["아랫집에 누수 피해를 줬을 때 보상되나요?", "일상생활배상책임의 자기부담금은 얼마인가요?"]),
        ("제10조(보상하지 않는 손해)", "회사는 계약자나 피보험자의 고의 또는 중대한 과실, 지진·분화·해일 등 천재지변, 보험의 목적의 자연 소모로 인한 손해는 보상하지 않습니다.",
         ["지진으로 집이 부서지면 화재보험으로 보상되나요?", "노후로 낡은 배관 손해도 보상되나요?"]),
        ("제14조(손해방지의무)", "보험사고가 생긴 때 계약자와 피보험자는 손해의 방지와 경감에 힘써야 하며, 이를 위해 지출한 필요하고 유익한 비용은 회사가 부담합니다.",
         ["불이 번지지 않게 막느라 쓴 비용도 돌려받나요?", "손해방지를 위해 쓴 비용은 누가 부담하나요?"]),
    ],
}

CONSULT_INTENTS = {
    "보상문의": ["지난주에 접수한 사고 보상 진행 상황이 궁금해서요.", "수리비가 얼마나 나오는지 확인하고 싶어요.", "치료비 청구했는데 언제 지급되나요?"],
    "서류문의": ["보험금 청구하려면 어떤 서류가 필요한가요?", "진단서 말고 영수증만 내도 되나요?"],
    "갱신문의": ["실손 갱신 안내 문자를 받았는데 보험료가 왜 올랐나요?", "자동차보험 만기가 다가오는데 갱신하려고요."],
    "추가가입": ["아이가 태어나서 보장을 추가하고 싶어요.", "암진단비를 더 늘릴 수 있을까요?", "운전자 보험도 같이 들고 싶어요."],
    "해지문의": ["보험료가 부담돼서 해지를 고민 중이에요.", "다른 회사로 옮기면 해지 환급금이 얼마인가요?"],
    "불만": ["보상 담당자와 연락이 잘 안 돼서 답답합니다.", "지급이 너무 늦어지고 있어요."],
}
AGENT_REPLY = {
    "보상문의": "확인해 보니 현재 손해사정 단계이며 서류 검토 후 7일 이내 지급 예정입니다.",
    "서류문의": "청구 금액 100만원 이하는 진료비 영수증과 세부내역서로 청구 가능합니다.",
    "갱신문의": "갱신 보험료는 연령 증가와 위험률 변동이 반영되었고, 갱신 15일 전 안내드렸습니다.",
    "추가가입": "담당 설계사님께 상담 요청을 남겨 드리고 맞춤 설계안을 안내해 드리겠습니다.",
    "해지문의": "해지 시 환급금과 보장 공백을 함께 안내해 드리며, 감액 완납 같은 대안도 있습니다.",
    "불만": "불편을 드려 죄송합니다. 보상 담당자에게 오늘 중 회신하도록 요청하겠습니다.",
}


def rrn():
    y = rnd.randint(55, 99); m = rnd.randint(1, 12); d = rnd.randint(1, 28)
    return f"{y:02d}{m:02d}{d:02d}-{rnd.choice('12')}{rnd.randint(0, 999999):06d}"


def phone():
    return f"010-{rnd.randint(1000, 9999)}-{rnd.randint(1000, 9999)}"


def account():
    return f"{rnd.choice(['110', '352', '1002', '3333'])}-{rnd.randint(100, 999)}-{rnd.randint(100000, 999999)}"


def write_csv(path, rows):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
        w.writeheader(); w.writerows(rows)


def inject_core_issues(core, customers, policies, policy_cov, claims, rings):
    """기간계 데이터에서 AI용 데이터를 만들 때 실제로 부딪히는 문제 케이스를 넣는다.
    본 데이터 생성과 다른 난수열을 써서, 약관·OCR·STT와 RAG 평가 결과는 그대로 둔다.

    1) 계약 상태 이력: 현재 상태만 보면 사고 당시 상태를 알 수 없다(실효·부활, 만기, 해지 이력)
    2) 실효 기간 중 사고 청구: 사고일 기준(Point-in-Time) 계약 상태로만 잡힌다
    3) 동일인 중복 고객번호: 채널별 가입으로 한 사람이 고객번호 2개를 가진다(고객 통합 필요)
    4) 중복 청구: 같은 사고(고객·사고일·담보·병원·금액)가 두 번 접수된다
    5) 날짜 이상: 접수일이 사고일보다 빠름(입력 오류), 보장개시 전 사고
    6) 레거시 코드: 청구 상태가 구 시스템 코드('01'~'04')로 섞여 들어온다
    """
    r = random.Random(SEED + 1)
    cases = {"rings": [[c["customer_id"] for c in ring] for ring in rings]}
    far = "9999-12-31"
    # 1) 계약 상태 이력 (유효시작일 이상, 유효종료일 미만)
    hist = []
    lapse = {}
    claimed = {c["policy_id"] for c in claims}
    keep = [p for p in policies if p["status"] == "유지" and p["policy_id"] not in claimed]
    lapsed = set(p["policy_id"] for p in r.sample(keep, 12))
    for p in policies:
        st, en = date.fromisoformat(p["start_date"]), date.fromisoformat(p["end_date"])
        if p["status"] == "만기":
            hist += [(p["policy_id"], "유지", str(st), str(en)), (p["policy_id"], "만기", str(en), far)]
        elif p["status"] == "해지":
            t = st + timedelta(days=r.randint(30, 300))
            hist += [(p["policy_id"], "유지", str(st), str(t)), (p["policy_id"], "해지", str(t), far)]
        elif p["policy_id"] in lapsed:
            l1 = st + timedelta(days=r.randint(60, 200)); l2 = l1 + timedelta(days=r.randint(40, 90))
            lapse[p["policy_id"]] = (l1, l2)
            hist += [(p["policy_id"], "유지", str(st), str(l1)), (p["policy_id"], "실효", str(l1), str(l2)),
                     (p["policy_id"], "유지", str(l2), far)]
        else:
            hist.append((p["policy_id"], "유지", str(st), far))
    cov_by_policy = {}
    for pc in policy_cov:
        cov_by_policy.setdefault(pc["policy_id"], []).append(pc["coverage_id"])
    acct = {c["customer_id"]: c["bank_account"] for c in customers}
    cust_by_id = {c["customer_id"]: c for c in customers}
    pol_by_id = {p["policy_id"]: p for p in policies}
    nid = [len(claims)]

    def new_claim(pol, acc_date, rep_date, **kw):
        nid[0] += 1
        row = {"claim_id": f"CL{nid[0]:05d}", "policy_id": pol["policy_id"], "customer_id": pol["customer_id"],
               "coverage_id": r.choice(cov_by_policy[pol["policy_id"]]), "accident_date": str(acc_date),
               "report_date": str(rep_date), "hospital": r.choice(HOSPITALS),
               "claim_amount": r.randint(5, 300) * 10000, "status": "접수", "payee_account": acct[pol["customer_id"]]}
        row.update(kw)
        claims.append(row)
        return row["claim_id"]
    # 2) 실효 기간 중 사고
    cases["lapse_accident"] = []
    for pid in r.sample(sorted(lapse), 6):
        l1, l2 = lapse[pid]
        acc = l1 + timedelta(days=r.randint(1, (l2 - l1).days - 1))
        cases["lapse_accident"].append(new_claim(pol_by_id[pid], acc, acc + timedelta(days=r.randint(1, 10))))
    # 3) 동일인 중복 고객번호 (같은 주민번호·이름·계좌, 다른 고객번호·연락처)
    ring_ids = {c for ring in cases["rings"] for c in ring}
    origin = r.sample([c for c in customers if c["customer_id"] not in ring_ids], 5)
    cases["duplicate_customer"] = []
    for k, c in enumerate(origin, 1):
        dup = dict(c, customer_id=f"CU{len(customers) + 1:04d}", phone=f"010-{r.randint(1000, 9999)}-{r.randint(1000, 9999)}",
                   join_date=str(date(2024, 1, 1) + timedelta(days=r.randint(0, 600))))
        customers.append(dup)
        cases["duplicate_customer"].append([c["customer_id"], dup["customer_id"]])
        prod = r.choice(["P-AUTO", "P-HOME"])
        st = date.fromisoformat(dup["join_date"])
        pol = {"policy_id": f"PL{len(policies) + 1:05d}", "customer_id": dup["customer_id"], "product_id": prod,
               "agent_id": f"AG{r.randint(1, 20):03d}", "start_date": str(st), "end_date": str(st + timedelta(days=365)),
               "status": "유지", "premium_monthly": r.randint(2, 15) * 10000}
        policies.append(pol)
        hist.append((pol["policy_id"], "유지", str(st), far))
        covs = {"P-AUTO": ["CV-A1", "CV-A2", "CV-A3"], "P-HOME": ["CV-F1", "CV-F2", "CV-F3"]}[prod]
        for cid in covs[:2]:
            policy_cov.append({"policy_id": pol["policy_id"], "coverage_id": cid, "sum_insured": 30000000})
        cov_by_policy[pol["policy_id"]] = covs[:2]
    # 4) 중복 청구
    base = [c for c in claims[:nid[0]] if c["claim_id"] not in cases["lapse_accident"]]
    cases["duplicate_claim"] = []
    for c in r.sample(base, 5):
        nid[0] += 1
        dup = dict(c, claim_id=f"CL{nid[0]:05d}", status="접수",
                   report_date=str(date.fromisoformat(c["report_date"]) + timedelta(days=r.randint(3, 20))))
        claims.append(dup)
        cases["duplicate_claim"].append([c["claim_id"], dup["claim_id"]])
    # 5) 날짜 이상
    active = [p for p in policies if p["status"] == "유지" and p["policy_id"] not in lapse and p["policy_id"] in cov_by_policy]
    cases["report_before_accident"] = []
    for pol in r.sample(active, 4):
        acc = date.fromisoformat(pol["start_date"]) + timedelta(days=r.randint(30, 200))
        cases["report_before_accident"].append(new_claim(pol, acc, acc - timedelta(days=r.randint(1, 5))))
    cases["accident_before_start"] = []
    for pol in r.sample(active, 4):
        acc = date.fromisoformat(pol["start_date"]) - timedelta(days=r.randint(3, 40))
        cases["accident_before_start"].append(new_claim(pol, acc, acc + timedelta(days=r.randint(30, 60))))
    # 6) 레거시 코드: 청구 상태 일부가 구 시스템 코드로 들어옴
    legacy = {"접수": "01", "심사중": "02", "지급완료": "03", "부지급": "04"}
    cases["legacy_status_code"] = 0
    for c in claims:
        if r.random() < 0.12:
            c["status"] = legacy[c["status"]]
            cases["legacy_status_code"] += 1
    code_master = [{"code_group": "CLAIM_STATUS", "code": v, "value": k} for k, v in legacy.items()]
    hist_rows = [{"policy_id": a, "status": b, "valid_from": c, "valid_to": d} for a, b, c, d in hist]
    for name, rows in [("customers", customers), ("policies", policies), ("policy_coverages", policy_cov),
                       ("claims", claims), ("policy_status_history", hist_rows), ("code_master", code_master)]:
        write_csv(os.path.join(core, f"{name}.csv"), rows)
    with open(os.path.join(ROOT, "eval", "core_issue_cases.json"), "w", encoding="utf-8") as f:
        json.dump(cases, f, ensure_ascii=False, indent=1)
    return cases


def main():
    core = os.path.join(ROOT, "core")
    # ---------- 기간계 정형 ----------
    agents = [{"agent_id": f"AG{i:03d}", "channel": rnd.choice(CHANNELS), "region": rnd.choice(REGIONS)} for i in range(1, 21)]
    customers = []
    for i in range(1, 301):
        customers.append({"customer_id": f"CU{i:04d}", "name": rnd.choice(SURNAMES) + rnd.choice(GIVEN),
                          "rrn": rrn(), "phone": phone(), "bank_account": account(),
                          "region": rnd.choice(REGIONS), "join_date": str(date(2015, 1, 1) + timedelta(days=rnd.randint(0, 3600)))})
    # 사기 의심 패턴 주입: 서로 다른 고객 3그룹이 같은 계좌·연락처를 공유
    rings = [customers[10:14], customers[50:53], customers[120:124]]
    for ring in rings:
        acc, ph = account(), phone()
        for c in ring:
            c["bank_account"] = acc
            if rnd.random() < 0.7:
                c["phone"] = ph
    products, coverages = [], []
    for p in PRODUCTS:
        products.append({"product_id": p["product_id"], "name": p["name"], "line": p["line"]})
        for cid, cname in p["coverages"]:
            coverages.append({"coverage_id": cid, "product_id": p["product_id"], "name": cname})
    policies, policy_cov = [], []
    pid = 1
    for c in customers:
        for _ in range(rnd.choice([1, 1, 2, 2, 3])):
            p = rnd.choice(PRODUCTS)
            start = date(2021, 1, 1) + timedelta(days=rnd.randint(0, 1400))
            pol = {"policy_id": f"PL{pid:05d}", "customer_id": c["customer_id"], "product_id": p["product_id"],
                   "agent_id": rnd.choice(agents)["agent_id"], "start_date": str(start),
                   "end_date": str(start + timedelta(days=365 if p["line"] != "장기" else 365 * 20)),
                   "status": rnd.choices(["유지", "만기", "해지"], [0.75, 0.15, 0.10])[0],
                   "premium_monthly": rnd.randint(2, 30) * 10000}
            policies.append(pol)
            covs = rnd.sample(p["coverages"], k=rnd.randint(2, len(p["coverages"])))
            for cid, _ in covs:
                policy_cov.append({"policy_id": pol["policy_id"], "coverage_id": cid, "sum_insured": rnd.choice([1000, 3000, 5000, 10000]) * 10000})
            pid += 1
    cov_by_policy = {}
    for pc in policy_cov:
        cov_by_policy.setdefault(pc["policy_id"], []).append(pc["coverage_id"])
    claims = []
    ring_ids = {c["customer_id"] for r in rings for c in r}
    active = [p for p in policies if p["status"] != "해지"]
    claim_policies = rnd.sample(active, 230) + [p for p in active if p["customer_id"] in ring_ids]
    for i, pol in enumerate(claim_policies, 1):
        acc_date = date.fromisoformat(pol["start_date"]) + timedelta(days=rnd.randint(10, 360))
        hosp = rnd.choice(HOSPITALS[:3]) if pol["customer_id"] in ring_ids else rnd.choice(HOSPITALS)
        claims.append({"claim_id": f"CL{i:05d}", "policy_id": pol["policy_id"], "customer_id": pol["customer_id"],
                       "coverage_id": rnd.choice(cov_by_policy[pol["policy_id"]]), "accident_date": str(acc_date),
                       "report_date": str(acc_date + timedelta(days=rnd.choice([0, 1, 2, 3, 15, 40]))),
                       "hospital": hosp, "claim_amount": rnd.randint(5, 400) * 10000,
                       "status": rnd.choices(["접수", "심사중", "지급완료", "부지급"], [0.15, 0.25, 0.5, 0.1])[0],
                       "payee_account": next(c["bank_account"] for c in customers if c["customer_id"] == pol["customer_id"])})
    for name, rows in [("agents", agents), ("customers", customers), ("products", products), ("coverages", coverages),
                       ("policies", policies), ("policy_coverages", policy_cov), ("claims", claims)]:
        write_csv(os.path.join(core, f"{name}.csv"), rows)

    # ---------- 약관 PDF ----------
    pdfmetrics.registerFont(TTFont("KR", korean_font(), subfontIndex=0))
    os.makedirs(os.path.join(ROOT, "terms"), exist_ok=True)
    eval_rows = []
    for p in PRODUCTS:
        path = os.path.join(ROOT, "terms", f"{p['product_id']}_약관.pdf")
        cv = canvas.Canvas(path, pagesize=A4)
        w, h = A4
        y = h - 60
        cv.setFont("KR", 15); cv.drawString(50, y, f"{p['name']} 보통약관 (샘플)"); y -= 34
        for title, body, qs in TERMS[p["product_id"]]:
            if y < 140:
                cv.showPage(); y = h - 60
            cv.setFont("KR", 12); cv.drawString(50, y, title); y -= 20
            cv.setFont("KR", 10)
            line = ""
            for ch in body:
                line += ch
                if pdfmetrics.stringWidth(line, "KR", 10) > w - 110:
                    cv.drawString(55, y, line); y -= 15; line = ""
            if line:
                cv.drawString(55, y, line); y -= 15
            y -= 12
            for q in qs:
                eval_rows.append({"question": q, "product_id": p["product_id"], "gold_source": "terms", "gold_key": f"{p['product_id']}|{title}"})
        cv.save()

    # ---------- 청구 서류 OCR 결과 ----------
    ocr_dir = os.path.join(ROOT, "ocr"); os.makedirs(ocr_dir, exist_ok=True)
    cust = {c["customer_id"]: c for c in customers}
    covname = {c["coverage_id"]: c["name"] for c in coverages}
    DIAG = {"CV-H1": ("S82.0", "슬개골 골절"), "CV-H2": ("J06.9", "급성 상기도 감염"), "CV-H3": ("C16.9", "위암"),
            "CV-H4": ("K35.8", "급성 충수염"), "CV-A3": ("S13.4", "경추 염좌"), "CV-A1": ("S33.5", "요추 염좌")}
    n_docs = 0
    for cl in claims:
        c = cust[cl["customer_id"]]
        doc_types = ["진단서", "진료비영수증"] if cl["coverage_id"].startswith(("CV-H", "CV-A1", "CV-A3")) else ["사고경위서"]
        for dt in doc_types:
            code, dname = DIAG.get(cl["coverage_id"], ("T14.9", "상세불명 손상"))
            if dt == "진단서":
                kv = {"환자성명": c["name"], "주민등록번호": c["rrn"], "병명": dname, "질병분류코드": code,
                      "발병일": cl["accident_date"], "진단일": cl["report_date"], "의료기관": cl["hospital"]}
                lines = [f"진 단 서", f"환자성명 {c['name']}  주민등록번호 {c['rrn']}", f"병명 {dname} ({code})",
                         f"발병일 {cl['accident_date']}  진단일 {cl['report_date']}", f"향후 치료 의견: 약 {rnd.randint(2, 8)}주간 치료 요함", f"의료기관 {cl['hospital']}"]
            elif dt == "진료비영수증":
                total = int(cl["claim_amount"]); covered = int(total * rnd.uniform(0.3, 0.6))
                kv = {"환자성명": c["name"], "진료기간": f"{cl['accident_date']}~{cl['report_date']}", "급여 본인부담": str(covered),
                      "비급여": str(total - covered), "합계": str(total), "의료기관": cl["hospital"]}
                lines = ["진료비 계산서·영수증", f"환자성명 {c['name']}  연락처 {c['phone']}", f"급여 본인부담금 {covered:,}원  비급여 {total - covered:,}원",
                         f"합계 {total:,}원", f"의료기관 {cl['hospital']}  수납일 {cl['report_date']}"]
            else:
                kv = {"신고인": c["name"], "연락처": c["phone"], "사고일시": cl["accident_date"], "사고장소": f"{c['region']} 일대",
                      "피해내용": covname[cl["coverage_id"]]}
                lines = ["사고경위서", f"신고인 {c['name']}  연락처 {c['phone']}", f"사고일시 {cl['accident_date']}  장소 {c['region']} 일대",
                         f"경위: {rnd.choice(['신호 대기 중 후방 추돌', '주차장에서 접촉 사고', '주방 화재로 그을음 피해', '배관 누수로 아랫집 천장 손상'])}",
                         f"피해 담보: {covname[cl['coverage_id']]}"]
            low_quality = rnd.random() < 0.08  # 저화질 스캔
            blocks = [{"BlockType": "LINE", "Text": t, "Confidence": round(rnd.uniform(55, 78) if low_quality else rnd.uniform(90, 99.8), 2)} for t in lines]
            blocks += [{"BlockType": "KEY_VALUE", "Key": k, "Value": v, "Confidence": round(rnd.uniform(85, 99.5), 2)} for k, v in kv.items()]
            doc = {"DocumentMetadata": {"Pages": 1}, "source_file": f"{cl['claim_id']}_{dt}.jpg", "claim_id": cl["claim_id"], "doc_type": dt, "Blocks": blocks}
            with open(os.path.join(ocr_dir, f"{cl['claim_id']}_{dt}.json"), "w", encoding="utf-8") as f:
                json.dump(doc, f, ensure_ascii=False, indent=1)
            n_docs += 1
            if dt == "진단서" and rnd.random() < 0.15:
                eval_rows.append({"question": f"청구 {cl['claim_id']}의 진단 병명과 질병분류코드는?", "product_id": "", "gold_source": "ocr", "gold_key": f"{cl['claim_id']}|진단서"})
    # 데이터 품질 이슈 주입: 중복 수신 파일, 청구번호 누락 문서
    dup = sorted(os.listdir(ocr_dir))[0]
    with open(os.path.join(ocr_dir, dup), encoding="utf-8") as f:
        dup_doc = json.load(f)
    with open(os.path.join(ocr_dir, "RESEND_" + dup), "w", encoding="utf-8") as f:
        json.dump(dup_doc, f, ensure_ascii=False, indent=1)
    orphan = dict(dup_doc); orphan["claim_id"] = None; orphan["source_file"] = "UNKNOWN_scan_0001.jpg"
    with open(os.path.join(ocr_dir, "UNKNOWN_scan_0001.json"), "w", encoding="utf-8") as f:
        json.dump(orphan, f, ensure_ascii=False, indent=1)

    # ---------- 상담 녹취 STT 결과 ----------
    stt_dir = os.path.join(ROOT, "stt"); os.makedirs(stt_dir, exist_ok=True)
    claims_by_cust = {}
    for cl in claims:
        claims_by_cust.setdefault(cl["customer_id"], []).append(cl)
    pol_by_cust = {}
    for p in policies:
        pol_by_cust.setdefault(p["customer_id"], []).append(p)
    for i in range(1, 421):
        c = rnd.choice(customers)
        intent = rnd.choices(list(CONSULT_INTENTS), [0.3, 0.15, 0.15, 0.15, 0.13, 0.12])[0]
        if c["customer_id"] in claims_by_cust and intent in ("보상문의", "불만"):
            ref_claim = rnd.choice(claims_by_cust[c["customer_id"]])["claim_id"]
        else:
            ref_claim = None
        ref_policy = rnd.choice(pol_by_cust[c["customer_id"]])["policy_id"]
        t, segs = 0.0, []
        utter = [("spk_0", "안녕하세요, 고객센터 상담원입니다. 무엇을 도와드릴까요?"),
                 ("spk_1", f"네, 저는 {c['name']}이고 연락처는 {c['phone']}입니다. " + rnd.choice(CONSULT_INTENTS[intent])),
                 ("spk_0", "본인 확인을 위해 주민등록번호 앞자리와 뒷자리 첫 번호를 말씀해 주세요."),
                 ("spk_1", f"{c['rrn'][:8]}이요."),
                 ("spk_0", ("청구번호 " + ref_claim + " 건으로 확인됩니다. ") if ref_claim else f"계약번호 {ref_policy} 확인되었습니다. "),
                 ("spk_0", AGENT_REPLY[intent]),
                 ("spk_1", "네 알겠습니다. 감사합니다.")]
        for spk, text in utter:
            dur = round(len(text) * 0.12 + rnd.uniform(0.5, 1.5), 2)
            segs.append({"speaker_label": spk, "start_time": round(t, 2), "end_time": round(t + dur, 2), "transcript": text,
                         "confidence": round(rnd.uniform(0.82, 0.98), 3)})
            t += dur + rnd.uniform(0.2, 1.0)
        call = {"jobName": f"CALL{i:05d}", "call_date": str(date(2025, 1, 1) + timedelta(days=rnd.randint(0, 600))),
                "customer_id": c["customer_id"], "agent_channel": "콜센터", "intent_label": intent,
                "results": {"language_code": "ko-KR", "speaker_segments": segs, "transcripts": [{"transcript": " ".join(s["transcript"] for s in segs)}]}}
        with open(os.path.join(stt_dir, f"CALL{i:05d}.json"), "w", encoding="utf-8") as f:
            json.dump(call, f, ensure_ascii=False, indent=1)

    write_csv(os.path.join(ROOT, "eval", "rag_eval_set.csv"), eval_rows)
    issues = inject_core_issues(core, customers, policies, policy_cov, claims, rings)
    print(json.dumps({"customers": len(customers), "policies": len(policies), "claims": len(claims), "ocr_docs": n_docs + 2,
                      "calls": 420, "terms_pdf": len(PRODUCTS), "eval_questions": len(eval_rows)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
