"""운영 고도화(프로젝트 4)용 합성 데이터 생성

기존 원천(data/raw)은 건드리지 않고 data/raw/ops/ 아래에 추가 원천과 정답셋을 만든다.
- terms_versions/ : 상품별 약관 개정판 PDF(시행일), 보통약관·특별약관·별표 계층
- eval_terms_pit.csv : 계약 컨텍스트(상품·계약일·가입 특약) + 정답 조항·시행 버전
- ocr_batch/ : 신규 수신 청구서류 OCR 응답(필드별 신뢰도). 저화질 스캔과 '신뢰도는 높은 오인식'을 함께 주입
- ocr_field_truth.json : 주입한 필드 오인식 정답
- change_batch.json : 증분 색인 시나리오(청구 철회로 삭제할 서류)

    python src/gen_ops.py data/raw
"""
import csv, json, os, random, sys

from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas

sys.path.insert(0, os.path.dirname(__file__))
from gen_data import PRODUCTS, TERMS, korean_font  # noqa: E402

RAW = sys.argv[1] if len(sys.argv) > 1 else "data/raw"
OPS = os.path.join(RAW, "ops")
rnd = random.Random(4242)  # 기존 데이터와 독립된 난수열

V1, V2 = "2021-01-01", "2024-04-01"   # 시행일
# 2024-04-01 개정 조항: (상품, 조항) → 개정 후 본문
REVISED = {
    ("P-AUTO", "제20조(자기차량손해)"): "회사는 피보험자동차에 직접적으로 생긴 손해를 보험가입금액 한도 내에서 보상합니다. 다만 손해액의 20%를 자기부담금으로 하되 최저 20만원, 최고 50만원을 공제한 금액을 지급합니다.",
    ("P-AUTO", "제42조(긴급출동서비스)"): "회사는 피보험자동차가 운행 중 고장으로 운행이 불가능한 경우 긴급견인, 배터리 충전, 비상급유, 타이어 교체 서비스를 연 5회 한도로 제공합니다. 긴급견인은 40km까지 무료로 합니다.",
    ("P-HLTH", "제3조(상해입원의료비)"): "회사는 피보험자가 상해로 병원에 입원하여 치료를 받은 경우 입원실료, 입원제비용, 수술비를 합한 금액에서 급여 의료비는 20%, 비급여 의료비는 30%를 자기부담금으로 공제한 금액을 보상합니다.",
    ("P-HLTH", "제4조(질병통원의료비)"): "회사는 피보험자가 질병으로 병원에 통원하여 치료를 받은 경우 방문 1회당 공제금액을 차감한 금액을 보상합니다. 급여는 통원 1회당 20만원, 비급여는 통원 1회당 20만원과 연간 100회를 한도로 합니다.",
    ("P-HOME", "제5조(임시거주비)"): "회사는 보험의 목적인 주택이 화재로 거주할 수 없게 된 경우 임시거주비를 1일 15만원, 최대 60일 한도로 지급합니다.",
    ("P-HOME", "제7조(가족일상생활배상책임)"): "회사는 피보험자와 가족이 일상생활 중 우연한 사고로 타인의 신체나 재물에 손해를 입혀 법률상 배상책임을 부담한 경우 보상합니다. 다만 대물 사고는 자기부담금 20만원을 공제합니다.",
}
# 개정 조항의 시점 의존 질문(개정 전후 답이 다름)
REVISED_Q = {
    ("P-AUTO", "제20조(자기차량손해)"): ["자차 사고 나면 자기부담금은 얼마를 내나요?", "내 차 수리비에서 공제되는 금액은 얼마인가요?"],
    ("P-AUTO", "제42조(긴급출동서비스)"): ["긴급출동은 1년에 몇 번까지 무료인가요?", "견인 서비스는 몇 km까지 무료인가요?"],
    ("P-HLTH", "제3조(상해입원의료비)"): ["다쳐서 입원하면 자기부담금은 몇 퍼센트인가요?", "비급여 입원비도 같은 비율로 공제되나요?"],
    ("P-HLTH", "제4조(질병통원의료비)"): ["통원 치료비는 한 번에 얼마까지 나오나요?", "비급여 통원은 연간 몇 회까지 보상되나요?"],
    ("P-HOME", "제5조(임시거주비)"): ["화재로 호텔에 머물면 하루 얼마까지 나오나요?", "임시거주비는 최대 며칠까지 받을 수 있나요?"],
    ("P-HOME", "제7조(가족일상생활배상책임)"): ["아랫집 물이 새서 배상하면 자기부담금은 얼마인가요?", "일상생활배상 대물 사고 공제금액은?"],
}
# 특별약관(가입한 계약만 적용) — 시행 버전과 무관하게 동일
RIDERS = {
    "P-AUTO": ("다른자동차운전담보 특별약관", "제1조(보상하는 손해)", "회사는 기명피보험자와 그 배우자가 다른 자동차를 운전하던 중 생긴 사고로 보통약관의 대인배상, 대물배상, 자기신체사고에서 보상하는 손해를 보상합니다. 다른 자동차는 자가용 승용차에 한합니다.",
               ["친구 차를 빌려 운전하다 사고가 나면 보상되나요?", "남의 차 운전 중 사고도 내 보험으로 처리되나요?"]),
    "P-HLTH": ("비급여 도수치료·체외충격파·증식치료 특별약관", "제1조(보상하는 손해)", "회사는 피보험자가 도수치료, 체외충격파치료, 증식치료를 받은 경우 비급여 의료비에서 1회당 공제금액을 차감한 금액을 보상합니다. 세 치료를 합하여 연간 350만원, 50회를 한도로 합니다.",
               ["도수치료 비용도 보상되나요?", "체외충격파 치료는 1년에 몇 회까지 되나요?"]),
    "P-HOME": ("급배수시설 누출손해 특별약관", "제1조(보상하는 손해)", "회사는 급배수시설의 누출로 보험의 목적에 생긴 손해를 보상합니다. 다만 1사고당 자기부담금 50만원을 공제하며, 배관의 자연 노후로 인한 배관 자체의 수리비는 보상하지 않습니다.",
               ["배관이 터져서 우리 집 바닥이 젖었는데 보상되나요?", "누수 손해 특약의 자기부담금은 얼마인가요?"]),
}
# 별표(지급 기준표)
APPENDIX = {
    "P-HLTH": ("별표1", "수술분류표", "수술분류에 따른 1회당 지급액: 1종 수술 10만원, 2종 수술 30만원, 3종 수술 50만원, 4종 수술 100만원, 5종 수술 300만원. 백내장 수술은 2종, 관절경 수술은 3종, 개두술은 5종으로 분류합니다.",
               ["관절경 수술을 받으면 수술비가 얼마 나오나요?", "5종 수술의 지급액은?"]),
    "P-AUTO": ("별표1", "상해등급별 보상한도", "자기신체사고 상해등급별 보상한도: 1급 1억5천만원, 4급 2천만원, 7급 1천만원, 10급 300만원, 12급 120만원, 14급 50만원. 경추 염좌는 12급, 요추 염좌는 12급으로 분류합니다.",
               ["목 염좌로 치료받으면 자기신체사고 한도는 얼마인가요?", "상해 1급의 보상한도는?"]),
}


def write_pdf(path, title, sections):
    """sections: [(구분 헤더, [(조항 제목, 본문)])]"""
    cv = canvas.Canvas(path, pagesize=A4)
    w, h = A4
    y = h - 60

    def text(s, size, x, gap):
        nonlocal y
        if y < 90:
            cv.showPage(); y = h - 60
        cv.setFont("KR", size); cv.drawString(x, y, s); y -= gap

    text(title, 15, 50, 30)
    for header, arts in sections:
        text(header, 13, 50, 24)
        for art, body in arts:
            text(art, 12, 50, 20)
            line = ""
            for ch in body:
                line += ch
                if pdfmetrics.stringWidth(line, "KR", 10) > w - 110:
                    text(line, 10, 55, 15); line = ""
            if line:
                text(line, 10, 55, 15)
            y -= 10
    cv.save()


def terms_versions(eval_rows):
    out = os.path.join(OPS, "terms_versions"); os.makedirs(out, exist_ok=True)
    for p in PRODUCTS:
        pid = p["product_id"]
        for eff in (V1, V2):
            base = [(t, REVISED.get((pid, t), b) if eff == V2 else b) for t, b, _ in TERMS[pid]]
            sections = [("[보통약관]", base)]
            if pid in RIDERS:
                name, art, body, _ = RIDERS[pid]
                sections.append((f"[특별약관] {name}", [(art, body)]))
            if pid in APPENDIX:
                no, name, body, _ = APPENDIX[pid]
                sections.append((f"[{no}] {name}", [(f"{no}({name})", body)]))
            write_pdf(os.path.join(out, f"{pid}_{eff}_약관.pdf"), f"{p['name']} 약관 (시행일 {eff})", sections)

    def contract_date(eff):
        y = rnd.choice([2021, 2022, 2023]) if eff == V1 else rnd.choice([2024, 2025])
        m = rnd.randint(5 if y == 2024 else 1, 12)
        return f"{y}-{m:02d}-{rnd.randint(1, 28):02d}"

    # 1) 개정 조항: 같은 질문을 개정 전·후 계약으로 각각 묻는다 → 답(시행 버전)이 다름
    for (pid, art), qs in REVISED_Q.items():
        for q in qs:
            for eff in (V1, V2):
                eval_rows.append({"question": q, "product_id": pid, "contract_date": contract_date(eff), "riders": "",
                                  "gold_doc": "보통약관", "gold_article": art, "gold_version": eff, "case": "개정 조항"})
    # 2) 개정되지 않은 조항: 시행 버전 근거 표기가 맞는지
    for p in PRODUCTS:
        pid = p["product_id"]
        for t, _, qs in TERMS[pid]:
            if (pid, t) in REVISED:
                continue
            eff = rnd.choice([V1, V2])
            eval_rows.append({"question": qs[0], "product_id": pid, "contract_date": contract_date(eff), "riders": "",
                              "gold_doc": "보통약관", "gold_article": t, "gold_version": eff, "case": "미개정 조항"})
    # 3) 특별약관: 가입한 계약만 근거가 될 수 있다
    for pid, (name, art, _, qs) in RIDERS.items():
        for q in qs:
            eff = rnd.choice([V1, V2])
            eval_rows.append({"question": q, "product_id": pid, "contract_date": contract_date(eff), "riders": name,
                              "gold_doc": "특별약관", "gold_article": f"{name}|{art}", "gold_version": eff, "case": "가입 특약"})
    # 4) 별표
    for pid, (no, name, _, qs) in APPENDIX.items():
        for q in qs:
            eff = rnd.choice([V1, V2])
            eval_rows.append({"question": q, "product_id": pid, "contract_date": contract_date(eff), "riders": "",
                              "gold_doc": "별표", "gold_article": f"{no}({name})", "gold_version": eff, "case": "별표"})


def ocr_batch():
    """신규 수신 청구서류 배치: 필드별 신뢰도 + 오인식 주입"""
    out = os.path.join(OPS, "ocr_batch"); os.makedirs(out, exist_ok=True)
    claims = list(csv.DictReader(open(os.path.join(RAW, "core", "claims.csv"), encoding="utf-8")))
    DIAG = [("S82.0", "슬개골 골절"), ("J06.9", "급성 상기도 감염"), ("C16.9", "위암"), ("K35.8", "급성 충수염"),
            ("S13.4", "경추 염좌"), ("S33.5", "요추 염좌"), ("M54.5", "요통"), ("H25.9", "노년백내장")]
    CRIT = {"합계", "급여 본인부담", "비급여", "질병분류코드", "발병일", "진단일"}
    truth, n = [], 0

    def misread(field, value):
        if field == "질병분류코드":                       # O↔0, 5↔S, 8↔B 혼동
            v = value.replace("0", "O", 1) if "0" in value else value.replace("S", "5", 1) if value.startswith("S") else value.replace("8", "B", 1)
            return v if v != value else value[:-1] + "O"
        if field in ("합계", "급여 본인부담", "비급여"):   # 숫자 한 자리 오인식
            i = rnd.randrange(len(value) - 3)
            return value[:i] + str((int(value[i]) + rnd.choice([1, 2, 3, 6])) % 10) + value[i + 1:]
        if field in ("발병일", "진단일"):                 # 연도 오인식(2→7 등)
            return value.replace("202", "207", 1)
        return value

    batch = rnd.sample(claims, 200)
    for cl in batch:
        acc, rep = cl["accident_date"], cl["report_date"]
        code, dname = rnd.choice(DIAG)
        total = int(cl["claim_amount"]); covered = int(total * rnd.uniform(0.3, 0.6)) // 10 * 10
        docs = {
            "진단서": {"병명": dname, "질병분류코드": code, "발병일": acc, "진단일": rep, "의료기관": cl["hospital"]},
            "진료비영수증": {"진료기간": f"{acc}~{rep}", "급여 본인부담": str(covered), "비급여": str(total - covered),
                         "합계": str(total), "의료기관": cl["hospital"]},
        }
        for dt, kv in docs.items():
            n += 1
            doc_id = f"B{n:04d}_{cl['claim_id']}_{dt}"
            low = rnd.random() < 0.08                                   # 저화질 스캔(문서 전체 신뢰도 낮음)
            fields = []
            for k, v in kv.items():
                conf = rnd.uniform(60, 85) if low else (rnd.uniform(80, 94.9) if rnd.random() < 0.12 else rnd.uniform(95, 99.8))
                val = v
                if low and k in CRIT and rnd.random() < 0.35:            # 저화질 → 오인식(신뢰도도 낮음)
                    val = misread(k, v)
                elif not low and k in CRIT and rnd.random() < 0.035:     # 정상 스캔인데 신뢰도 높은 오인식
                    val = misread(k, v); conf = rnd.uniform(95, 99.5)
                if val != v:
                    truth.append({"doc_id": doc_id, "field": k, "true": v, "ocr": val, "low_quality_scan": low})
                fields.append({"BlockType": "KEY_VALUE", "Key": k, "Value": val, "Confidence": round(conf, 2)})
            lines = [{"BlockType": "LINE", "Text": f"{k} {b['Value']}", "Confidence": round(rnd.uniform(55, 78) if low else rnd.uniform(90, 99.8), 2)}
                     for k, b in zip(kv, fields)]
            json.dump({"doc_id": doc_id, "claim_id": cl["claim_id"], "doc_type": dt, "Blocks": lines + fields},
                      open(os.path.join(out, f"{doc_id}.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    json.dump({"critical_fields": sorted(CRIT), "errors": truth},
              open(os.path.join(OPS, "ocr_field_truth.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return n, len(truth), sorted(c["claim_id"] for c in batch)


def change_batch(batch_ids):
    """증분 색인 시나리오: 다음 날 수신분 중 청구 철회로 삭제할 서류(검수 교정분은 ocr_field_truth로 반영)"""
    json.dump({"withdrawn_claims": rnd.sample(batch_ids, 3)},
              open(os.path.join(OPS, "change_batch.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)


def main():
    os.makedirs(OPS, exist_ok=True)
    pdfmetrics.registerFont(TTFont("KR", korean_font(), subfontIndex=0))
    rows = []
    terms_versions(rows)
    with open(os.path.join(OPS, "eval_terms_pit.csv"), "w", newline="", encoding="utf-8") as f:
        wr = csv.DictWriter(f, fieldnames=list(rows[0])); wr.writeheader(); wr.writerows(rows)
    n_docs, n_err, batch_ids = ocr_batch()
    change_batch(batch_ids)
    print(json.dumps({"terms_pdfs": len(PRODUCTS) * 2, "eval_terms_pit": len(rows), "ocr_batch_docs": n_docs,
                      "ocr_field_errors": n_err}, ensure_ascii=False))


if __name__ == "__main__":
    main()
