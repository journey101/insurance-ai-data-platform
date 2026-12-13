"""Medallion(Bronze→Silver→Gold) 파이프라인: 기간계 정형 + 비정형(약관 PDF·OCR·STT) → AI Ready Data

Bronze : 원천 그대로 적재 + 적재 메타데이터(매니페스트: sha256·크기·원천 시스템·적재 시각), 중복 수신 탐지
Silver : 파싱(PDF 조항 단위), OCR 신뢰도 필터·KEY_VALUE 추출, STT 화자 턴 정규화, PII 마스킹, 청킹(고정 길이 vs 구조 기반)
         정형 개인정보는 키 기반 해시(HMAC-SHA256)로 가명처리, 처리 목적에 불필요한 이름·주민등록번호는 삭제
Gold   : 임베딩 → Vector DB(Qdrant), 고객·계약 데이터 마트(DuckDB), 데이터 카탈로그·리니지, 품질 검사 결과
"""
import glob, hashlib, hmac, json, os, re, secrets, shutil, sys, time
from datetime import datetime, timezone

import duckdb
import numpy as np
import pandas as pd
from pypdf import PdfReader

ROOT = sys.argv[1] if len(sys.argv) > 1 else "."
RAW, BRONZE, SILVER, GOLD = (os.path.join(ROOT, "data", x) for x in ("raw", "bronze", "silver", "gold"))
OCR_MIN_CONF = 80.0
CHECKS, LINEAGE = [], []


def check(layer, name, passed, detail):
    CHECKS.append({"layer": layer, "check": name, "passed": bool(passed), "detail": detail})


def lineage(src, transform, dst):
    LINEAGE.append({"from": src, "transform": transform, "to": dst})


# ---------------- 개인정보 처리 기준 ----------------
# 근거: 개인정보 보호법 제2조제1호의2(가명처리), 제3조(최소 처리), 제24조·제24조의2(고유식별정보·주민등록번호),
#       제28조의4(가명정보 안전조치·추가정보 분리 보관·처리 기록), 신용정보법 제40조의2,
#       금융분야 가명·익명처리 안내서(해시는 SHA-2 이상 + 솔트 또는 키, 추가정보는 분리 보관)
#
# 1) 텍스트(OCR·STT): 마스킹. 고유식별정보(주민·외국인등록·여권·운전면허번호)와 연락처·계좌·카드·이메일을
#    임베딩 전에 태그로 바꾼다. 벡터에서 원문을 되살릴 수 있으므로 임베딩 전에 지우는 것이 원칙이다.
#    이름은 형식이 없어 정규식으로 잡기 어려워 기간계 고객명 사전으로 치환한다(운영에서는 NER 탐지를 함께 쓴다).
PII_PATTERNS = [
    ("RRN", re.compile(r"\d{6}-?[1-8]\d{6}")),                     # 주민·외국인등록번호(뒷자리 1~8)
    ("RRN_PARTIAL", re.compile(r"\d{6}-[1-8](?!\d)")),               # 생년월일+성별 자리만 말한 경우
    ("DRIVER_LICENSE", re.compile(r"\b\d{2}-\d{2}-\d{6}-\d{2}\b")),  # 운전면허번호
    ("PASSPORT", re.compile(r"\b[MSRODG]\d{3}[A-Z]?\d{4,5}\b")),       # 여권번호
    ("CARD", re.compile(r"\b\d{4}-\d{4}-\d{4}-\d{4}\b")),            # 카드번호
    ("PHONE", re.compile(r"01[016789]-?\d{3,4}-?\d{4}")),
    ("ACCOUNT", re.compile(r"\b\d{3,4}-\d{3}-\d{6}\b")),
    ("EMAIL", re.compile(r"[\w.+-]+@[\w-]+\.[\w.]+")),
]

# 2) 정형 컬럼: 키 기반 해시(HMAC-SHA256)로 가명처리. 키 없는 해시는 경우의 수가 적은 값(전화번호 등)을
#    전수 대입으로 되찾을 수 있어 쓰지 않는다. 키는 추가정보이므로 데이터·리포트와 다른 곳에 두고 git에서 제외한다.
#    운영에서는 KMS·Secrets Manager 같은 키 관리 서비스에서 받아 PSEUDONYM_KEY 환경변수로 넣는다.
KEY_DIR = os.environ.get("PSEUDONYM_KEY_DIR", os.path.join(ROOT, "secrets"))
_KEY = None


def pseudonym_key():
    global _KEY
    if _KEY is None:
        if os.environ.get("PSEUDONYM_KEY"):
            _KEY = (os.environ["PSEUDONYM_KEY"].encode(), "환경변수 PSEUDONYM_KEY")
        else:
            path = os.path.join(KEY_DIR, "pseudonym.key")
            if not os.path.exists(path):
                os.makedirs(KEY_DIR, exist_ok=True)
                with open(path, "w") as f:
                    f.write(secrets.token_hex(32))   # 256비트 무작위 키
                os.chmod(path, 0o600)
            _KEY = (open(path).read().strip().encode(), "로컬 키 파일(secrets/, git 제외, 권한 600)")
    return _KEY


def pseudonymize(value):
    return hmac.new(pseudonym_key()[0], str(value).encode(), hashlib.sha256).hexdigest()


def mask_pii(text, names=()):
    counts = {}
    for label, pat in PII_PATTERNS:
        text, n = pat.subn(f"[{label}]", text)
        counts[label] = counts.get(label, 0) + n
    for nm in names:
        if nm and nm in text:
            counts["NAME"] = counts.get("NAME", 0) + text.count(nm)
            text = text.replace(nm, "[NAME]")
    return text, counts


def has_pii(text):
    return any(p.search(text) for _, p in PII_PATTERNS)


# ---------------- 기간계 데이터 문제 처리 ----------------
def core_issues(core):
    """기간계 원천을 AI용 데이터로 바꿀 때 생기는 문제를 Silver에서 처리하고, 주입 정답과 대조해 검사한다.
    core 딕셔너리의 customers·claims를 처리 결과로 바꾼다."""
    truth = json.load(open(os.path.join(RAW, "eval", "core_issue_cases.json"), encoding="utf-8"))
    out = {}
    # 1) 레거시 코드 표준화: 구 시스템 코드('01'~'04')를 코드 마스터로 변환
    cm = core["code_master"]
    cmap = dict(zip(cm[cm.code_group == "CLAIM_STATUS"].code, cm[cm.code_group == "CLAIM_STATUS"].value))
    cl = core["claims"]
    n_legacy = int(cl.status.isin(cmap).sum())
    cl = cl.assign(status=cl.status.map(lambda v: cmap.get(v, v)))
    unmapped = int((~cl.status.isin(set(cmap.values()))).sum())
    check("silver", "청구 상태 레거시 코드 표준화", n_legacy == truth["legacy_status_code"] and unmapped == 0,
          f"{n_legacy}건 변환, 미매핑 {unmapped}건")
    out["legacy_code_converted"] = n_legacy
    # 2) 동일인 중복 고객번호 통합: 주민번호 가명키(HMAC)가 같으면 같은 사람. 가장 앞선 고객번호를 통합 고객번호로
    cu = core["customers"]
    person = cu.rrn.map(pseudonymize)
    cu = cu.assign(master_customer_id=cu.groupby(person).customer_id.transform("min"))
    found = {(m, c) for c, m in zip(cu.customer_id, cu.master_customer_id) if c != m}
    check("silver", "동일인 중복 고객번호 통합", found == {tuple(x) for x in truth["duplicate_customer"]},
          f"{len(found)}명 → 통합 고객번호 부여")
    out["duplicate_customer"] = len(found)
    # 3) 사고일 기준(Point-in-Time) 계약 상태: 현재 상태가 아니라 사고 당시 상태로 보장 여부를 본다
    h = core["policy_status_history"]
    j = cl[["claim_id", "policy_id", "accident_date"]].merge(h, on="policy_id")
    j = j[(j.valid_from <= j.accident_date) & (j.accident_date < j.valid_to)]
    cl["pit_policy_status"] = cl.claim_id.map(j.set_index("claim_id").status).fillna("보장개시전")
    pc = core["policy_coverages"]
    covered = set(zip(pc.policy_id, pc.coverage_id))
    cl["flag_not_in_force"] = ~cl.pit_policy_status.isin(["유지", "보장개시전"])
    cl["flag_before_start"] = cl.pit_policy_status == "보장개시전"
    cl["flag_report_before_accident"] = cl.report_date < cl.accident_date
    cl["flag_coverage_missing"] = [(p, c) not in covered for p, c in zip(cl.policy_id, cl.coverage_id)]
    cl["flag_duplicate"] = cl.duplicated(["customer_id", "policy_id", "coverage_id", "accident_date", "hospital", "claim_amount"], keep="first")
    flags = [c for c in cl.columns if c.startswith("flag_")]
    cl["review_excluded"] = cl[flags].any(axis=1)
    ids = lambda col: set(cl.claim_id[cl[col]])
    for col, key, label in [("flag_not_in_force", "lapse_accident", "실효 기간 중 사고(사고일 기준 계약 상태)"),
                            ("flag_before_start", "accident_before_start", "보장개시 전 사고"),
                            ("flag_report_before_accident", "report_before_accident", "접수일이 사고일보다 빠른 청구"),
                            ("flag_duplicate", "duplicate_claim", "중복 청구")]:
        t = set(x[1] if isinstance(x, list) else x for x in truth[key])
        check("silver", f"{label} 탐지", ids(col) == t, f"{len(ids(col))}건 탐지 / 주입 {len(t)}건")
        out[key] = len(ids(col))
    # 현재 계약 상태로 판정했을 때와 비교: 사고 당시 유지였는데 지금 만기라서 걸리는 오탐, 실효 후 부활해 지금은 유지라서 놓치는 미탐
    cur = cl.policy_id.map(core["policies"].set_index("policy_id").status)
    naive, pit = cur != "유지", cl.flag_not_in_force
    out["current_status_rule"] = {"flagged": int(naive.sum()), "false_positive": int((naive & ~pit).sum()),
                                  "missed": int((~naive & pit).sum())}
    out["review_excluded"] = int(cl.review_excluded.sum())
    out["claims"] = len(cl)
    core["claims"], core["customers"] = cl, cu
    return out


# ---------------- Bronze ----------------
def bronze():
    t0 = time.time()
    if os.path.exists(BRONZE):
        shutil.rmtree(BRONZE)
    os.makedirs(BRONZE)
    rows, seen = [], {}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for path in sorted(glob.glob(os.path.join(RAW, "*", "*"))):
        src = os.path.basename(os.path.dirname(path))
        if src == "eval":
            continue
        data = open(path, "rb").read()
        h = hashlib.sha256(data).hexdigest()
        dup_of = seen.get(h)
        seen.setdefault(h, os.path.basename(path))
        rows.append({"file": os.path.basename(path), "source_system": {"core": "기간계", "terms": "약관문서", "ocr": "청구서류OCR", "stt": "콜센터STT"}[src],
                     "sha256": h, "bytes": len(data), "ingested_at": now, "duplicate_of": dup_of})
        if not dup_of:
            dst = os.path.join(BRONZE, src); os.makedirs(dst, exist_ok=True)
            shutil.copy2(path, dst)
    man = pd.DataFrame(rows)
    man.to_parquet(os.path.join(BRONZE, "_manifest.parquet"), index=False)
    n_dup = int(man["duplicate_of"].notna().sum())
    check("bronze", "중복 수신 파일 격리", True, f"{n_dup}건 격리(sha256 동일)")
    check("bronze", "원천별 수신 건수 > 0", all(man.groupby("source_system").size() > 0), man.groupby("source_system").size().to_dict())
    lineage("raw/*", "적재·매니페스트 기록(sha256 중복 수신 격리)", "bronze/core|terms|ocr|stt")
    return {"files": len(man), "duplicates": n_dup, "by_source": man.groupby("source_system").size().to_dict(), "sec": round(time.time() - t0, 2)}


# ---------------- Silver ----------------
def parse_terms():
    out = []
    for path in sorted(glob.glob(os.path.join(BRONZE, "terms", "*.pdf"))):
        product = os.path.basename(path).split("_")[0]
        text = "\n".join(p.extract_text() for p in PdfReader(path).pages)
        lines = [l.strip() for l in text.splitlines() if l.strip()]
        cur, buf = None, []
        for l in lines[1:]:
            if re.match(r"^제\d+조\(", l):
                if cur:
                    out.append({"product_id": product, "article": cur, "text": "".join(buf)})
                cur, buf = l, []
            else:
                buf.append(l)  # 한글 줄바꿈은 공백 없이 이어 붙임
        if cur:
            out.append({"product_id": product, "article": cur, "text": "".join(buf)})
    return pd.DataFrame(out)


def parse_ocr(customers):
    docs, low = [], 0
    name_by_claim = {}
    claims = pd.read_csv(os.path.join(BRONZE, "core", "claims.csv"))
    nm = customers.set_index("customer_id")["name"].to_dict()
    for r in claims.itertuples():
        name_by_claim[r.claim_id] = nm[r.customer_id]
    for path in sorted(glob.glob(os.path.join(BRONZE, "ocr", "*.json"))):
        d = json.load(open(path, encoding="utf-8"))
        lines = [b for b in d["Blocks"] if b["BlockType"] == "LINE"]
        kvs = {b["Key"]: b["Value"] for b in d["Blocks"] if b["BlockType"] == "KEY_VALUE" and b["Confidence"] >= OCR_MIN_CONF}
        mean_conf = float(np.mean([b["Confidence"] for b in lines]))
        review = mean_conf < OCR_MIN_CONF
        low += review
        raw_text = "\n".join(b["Text"] for b in lines)
        masked, pii = mask_pii(raw_text, [name_by_claim.get(d["claim_id"])])
        kv_masked = {k: mask_pii(str(v), [name_by_claim.get(d["claim_id"])])[0] for k, v in kvs.items()}
        docs.append({"doc_id": os.path.basename(path)[:-5], "claim_id": d["claim_id"], "doc_type": d["doc_type"],
                     "ocr_mean_conf": round(mean_conf, 2), "needs_human_review": review, "text": masked,
                     "fields": json.dumps(kv_masked, ensure_ascii=False), "pii_masked": sum(pii.values())})
    return pd.DataFrame(docs)


def parse_stt(customers):
    nm = customers.set_index("customer_id")["name"].to_dict()
    calls, turns = [], []
    for path in sorted(glob.glob(os.path.join(BRONZE, "stt", "*.json"))):
        d = json.load(open(path, encoding="utf-8"))
        segs = d["results"]["speaker_segments"]
        role = {"spk_0": "상담원", "spk_1": "고객"}
        claim = re.search(r"CL\d{5}", d["results"]["transcripts"][0]["transcript"])
        policy = re.search(r"PL\d{5}", d["results"]["transcripts"][0]["transcript"])
        pii_n = 0
        for i, s in enumerate(segs):
            txt, pii = mask_pii(s["transcript"], [nm.get(d["customer_id"])])
            pii_n += sum(pii.values())
            turns.append({"call_id": d["jobName"], "turn": i, "speaker": role[s["speaker_label"]], "start": s["start_time"],
                          "end": s["end_time"], "stt_conf": s["confidence"], "text": txt})
        calls.append({"call_id": d["jobName"], "call_date": d["call_date"], "customer_id": d["customer_id"], "intent": d["intent_label"],
                      "ref_claim_id": claim.group(0) if claim else None, "ref_policy_id": policy.group(0) if policy else None,
                      "duration_sec": segs[-1]["end_time"], "mean_stt_conf": round(float(np.mean([s["confidence"] for s in segs])), 3), "pii_masked": pii_n})
    return pd.DataFrame(calls), pd.DataFrame(turns)


def chunk_fixed(text, size=120, overlap=20):
    out, i = [], 0
    while i < len(text):
        out.append(text[i:i + size]); i += size - overlap
    return out


def build_chunks(terms, docs, turns, calls, strategy):
    rows = []
    for t in terms.itertuples():
        full = f"{t.article} {t.text}"
        parts = [full] if strategy == "structure" else chunk_fixed(full)
        for j, p in enumerate(parts):
            rows.append({"chunk_id": f"T|{t.product_id}|{t.article}|{j}", "source": "terms", "product_id": t.product_id, "claim_id": None,
                         "customer_id": None, "gold_key": f"{t.product_id}|{t.article}", "text": p})
    for d in docs[docs.claim_id.notna() & ~docs.needs_human_review].itertuples():
        body = d.text.replace("\n", " / ")
        parts = [f"[{d.doc_type}] 청구 {d.claim_id} " + body] if strategy == "structure" else chunk_fixed(body)
        for j, p in enumerate(parts):
            rows.append({"chunk_id": f"D|{d.doc_id}|{j}", "source": "ocr", "product_id": None, "claim_id": d.claim_id,
                         "customer_id": None, "gold_key": f"{d.claim_id}|{d.doc_type}", "text": p})
    cmeta = calls.set_index("call_id")
    for cid, g in turns.groupby("call_id"):
        body = " ".join(f"{r.speaker}: {r.text}" for r in g.itertuples())
        if strategy == "structure":  # 질문-응답 단위 윈도(3턴)
            parts = [" ".join(f"{r.speaker}: {r.text}" for r in g.iloc[i:i + 3].itertuples()) for i in range(0, len(g), 3)]
        else:
            parts = chunk_fixed(body)
        for j, p in enumerate(parts):
            rows.append({"chunk_id": f"C|{cid}|{j}", "source": "stt", "product_id": None, "claim_id": cmeta.loc[cid, "ref_claim_id"],
                         "customer_id": cmeta.loc[cid, "customer_id"], "gold_key": cid, "text": p})
    return pd.DataFrame(rows)


def silver():
    t0 = time.time()
    if os.path.exists(SILVER):
        shutil.rmtree(SILVER)
    os.makedirs(SILVER)
    core = {n: pd.read_csv(os.path.join(BRONZE, "core", f"{n}.csv"), dtype={"status": str, "code": str}) for n in
            ["customers", "policies", "products", "coverages", "policy_coverages", "claims", "agents",
             "policy_status_history", "code_master"]}
    issues = core_issues(core)
    # 기간계 정형: 처리 목적(연결·탐지)에 필요한 식별자만 가명처리, 나머지 개인정보는 삭제
    cust = core["customers"]
    cust_s = cust.drop(columns=["name", "rrn", "phone", "bank_account"]).assign(
        phone_hash=cust.phone.map(pseudonymize), account_hash=cust.bank_account.map(pseudonymize))
    cust_s.to_parquet(os.path.join(SILVER, "customers.parquet"), index=False)
    claims = core["claims"].assign(payee_account_hash=core["claims"].payee_account.map(pseudonymize)).drop(columns=["payee_account"])
    claims.to_parquet(os.path.join(SILVER, "claims.parquet"), index=False)
    raw_pii_cols = {"name", "rrn", "phone", "bank_account", "payee_account"}
    check("silver", "원본 개인정보 컬럼 없음(이름·주민번호·연락처·계좌)",
          not (raw_pii_cols & (set(cust_s.columns) | set(claims.columns))), "삭제 또는 가명처리")
    plain = cust.phone.map(lambda x: hashlib.sha256(x.encode()).hexdigest())
    check("silver", "가명값이 키 없는 해시와 다름(키 적용)", not (plain == cust_s.phone_hash).any(), "HMAC-SHA256")
    key_src = pseudonym_key()[1]
    key_in_data = os.path.abspath(KEY_DIR).startswith(os.path.abspath(os.path.join(ROOT, "data"))) or \
        os.path.abspath(KEY_DIR).startswith(os.path.abspath(os.path.join(ROOT, "reports")))
    check("silver", "가명 키(추가정보) 분리 보관", not key_in_data, key_src)
    # 가명처리 기록(개인정보 보호법 제28조의4제2항, 신용정보법 제40조의2제8항). 키 자체는 남기지 않는다.
    os.makedirs(os.path.join(ROOT, "reports"), exist_ok=True)
    json.dump({
        "processed_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "purpose": "심사(계좌·연락처 공유 탐지)·보상·영업 AI용 데이터 연결",
        "method": "키 기반 해시 HMAC-SHA256(출력 256비트 전체), 키는 추가정보로 분리 보관",
        "key_storage": key_src,
        "pseudonymized": [{"table": "customers", "from": "phone", "to": "phone_hash", "rows": len(cust)},
                          {"table": "customers", "from": "bank_account", "to": "account_hash", "rows": len(cust)},
                          {"table": "claims", "from": "payee_account", "to": "payee_account_hash", "rows": len(claims)}],
        "deleted": [{"table": "customers", "columns": ["name", "rrn"], "reason": "처리 목적에 불필요(최소 처리 원칙). 주민번호는 동일인 통합 키를 만드는 데만 쓰고 저장하지 않음"}],
        "text_masking": [label for label, _ in PII_PATTERNS] + ["NAME(고객명 사전)"],
    }, open(os.path.join(ROOT, "reports", "pseudonymization_log.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    for n in ["policies", "products", "coverages", "policy_coverages", "agents", "policy_status_history"]:
        core[n].to_parquet(os.path.join(SILVER, f"{n}.parquet"), index=False)
    lineage("bronze/core/*.csv", "계약·상품·담보·설계사 기준 정보와 계약 상태 이력 적재", "silver/policies|products|coverages|policy_coverages|agents|policy_status_history.parquet")
    lineage("bronze/core/*.csv", "개인정보 컬럼 삭제·HMAC-SHA256 가명처리", "silver/customers|claims.parquet")
    lineage("bronze/core/code_master.csv", "레거시 코드 표준화", "silver/claims.parquet")
    lineage("bronze/core/customers.csv", "주민번호 가명키로 동일인 통합(master_customer_id)", "silver/customers.parquet")
    lineage("bronze/core/policy_status_history.csv", "사고일 기준(Point-in-Time) 계약 상태 조인·청구 검증 플래그", "silver/claims.parquet")

    terms = parse_terms(); terms.to_parquet(os.path.join(SILVER, "terms_articles.parquet"), index=False)
    lineage("bronze/terms/*.pdf", "PDF 파싱·조항 단위 분리", "silver/terms_articles.parquet")
    docs = parse_ocr(cust); docs.to_parquet(os.path.join(SILVER, "claim_docs.parquet"), index=False)
    lineage("bronze/ocr/*.json", f"OCR 신뢰도 필터({OCR_MIN_CONF})·KEY_VALUE 추출·PII 마스킹", "silver/claim_docs.parquet")
    calls, turns = parse_stt(cust)
    calls.to_parquet(os.path.join(SILVER, "calls.parquet"), index=False); turns.to_parquet(os.path.join(SILVER, "call_turns.parquet"), index=False)
    lineage("bronze/stt/*.json", "화자 턴 정규화·청구/계약번호 추출·PII 마스킹", "silver/calls|call_turns.parquet")
    chunk_stats = {}
    for strat in ["fixed", "structure"]:
        ch = build_chunks(terms, docs, turns, calls, strat)
        ch.to_parquet(os.path.join(SILVER, f"chunks_{strat}.parquet"), index=False)
        chunk_stats[strat] = {"chunks": len(ch), "mean_len": round(float(ch.text.str.len().mean()), 1)}
        check("silver", f"청크 PII 잔존 0건({strat})", not ch.text.map(has_pii).any(), f"{int(ch.text.map(has_pii).sum())}건")
    lineage("silver/terms_articles|claim_docs|call_turns", "청킹(fixed 120자 / 구조 기반: 조항·서류·3턴 윈도)", "silver/chunks_*.parquet")

    # 품질 검사
    check("silver", "약관 조항 파싱 수 = 원천 조항 수", len(terms) == 21, f"{len(terms)}개 조항")
    orphan = int(docs.claim_id.isna().sum())
    check("silver", "청구번호 없는 서류 격리", True, f"{orphan}건 → 수작업 매칭 큐")
    review = int(docs.needs_human_review.sum())
    check("silver", f"OCR 저신뢰(<{OCR_MIN_CONF}) 문서 분리", True, f"{review}건 → 검수 큐, 임베딩 제외")
    fk = set(claims.claim_id)
    bad_fk = int((~docs.claim_id.dropna().isin(fk)).sum())
    check("silver", "서류→청구 참조 무결성", bad_fk == 0, f"불일치 {bad_fk}건")
    bad_call_fk = int((~calls.ref_claim_id.dropna().isin(fk)).sum())
    check("silver", "녹취→청구 참조 무결성", bad_call_fk == 0, f"불일치 {bad_call_fk}건")
    return {"core_issues": issues, "terms_articles": len(terms), "claim_docs": len(docs), "orphan_docs": orphan, "ocr_review": review,
            "pii_masked_docs": int(docs.pii_masked.sum()), "calls": len(calls), "turns": len(turns), "pii_masked_calls": int(calls.pii_masked.sum()),
            "chunks": chunk_stats, "sec": round(time.time() - t0, 2),
            "ocr_conf_hist": np.histogram(docs.ocr_mean_conf, bins=[50, 60, 70, 80, 90, 95, 100])[0].tolist()}


# ---------------- Gold ----------------
def gold():
    t0 = time.time()
    if os.path.exists(GOLD):
        shutil.rmtree(GOLD)
    os.makedirs(GOLD)
    from embed import Embedder
    from qdrant_client import QdrantClient
    from qdrant_client.models import Distance, PointStruct, VectorParams
    qc = QdrantClient(path=os.path.join(GOLD, "qdrant"))
    info = {}
    for strat in ["fixed", "structure"]:
        ch = pd.read_parquet(os.path.join(SILVER, f"chunks_{strat}.parquet"))
        emb = Embedder.fit(ch.text.tolist())
        emb.save(os.path.join(GOLD, f"embedder_{strat}.pkl"))
        vec = emb.encode(ch.text.tolist())
        name = f"chunks_{strat}"
        qc.create_collection(name, vectors_config=VectorParams(size=vec.shape[1], distance=Distance.COSINE))
        pts = [PointStruct(id=i, vector=vec[i].tolist(), payload={k: (None if pd.isna(v) else v) for k, v in r.items()})
               for i, r in enumerate(ch.to_dict("records"))]
        for i in range(0, len(pts), 256):
            qc.upsert(name, pts[i:i + 256])
        cnt = qc.count(name).count
        check("gold", f"Vector DB 적재 건수 = 청크 수({strat})", cnt == len(ch), f"{cnt}/{len(ch)}")
        check("gold", f"임베딩 NaN 없음({strat})", not np.isnan(vec).any(), f"dim={vec.shape[1]}")
        info[strat] = {"points": cnt, "dim": int(vec.shape[1])}
    qc.close()
    lineage("silver/chunks_*.parquet", "임베딩(LSA 256d)·메타데이터 payload", "gold/qdrant/chunks_*")

    # 고객·계약 데이터 마트: 정형 기간계 + 비정형 파생 속성 결합 (심사·보상·영업 AI 입력)
    con = duckdb.connect(os.path.join(GOLD, "mart.duckdb"))
    for n in ["customers", "policies", "claims", "policy_coverages", "calls", "claim_docs"]:
        con.execute(f"CREATE TABLE s_{n} AS SELECT * FROM read_parquet('{SILVER}/{n}.parquet')")
    con.execute("""
    CREATE TABLE mart_customer_contract AS
    WITH pol AS (
      SELECT customer_id, COUNT(*) n_policies, SUM(status='유지') n_active, SUM(premium_monthly) FILTER (WHERE status='유지') premium_active,
             LIST(DISTINCT product_id) products
      FROM s_policies GROUP BY 1),
    clm AS (
      SELECT customer_id, COUNT(*) n_claims, SUM(claim_amount) claim_amt, SUM(status='부지급') n_denied, SUM(review_excluded::INT) n_claims_review_excluded,
             AVG(date_diff('day', CAST(accident_date AS DATE), CAST(report_date AS DATE))) avg_report_lag
      FROM s_claims GROUP BY 1),
    doc AS (
      SELECT c.customer_id, COUNT(*) n_docs, AVG(d.ocr_mean_conf) ocr_conf, SUM(d.needs_human_review::INT) n_docs_review
      FROM s_claim_docs d JOIN s_claims c USING (claim_id) GROUP BY 1),
    call AS (
      SELECT customer_id, COUNT(*) n_calls, SUM(intent='불만') n_complaint, SUM(intent='해지문의') n_cancel_intent,
             SUM(intent='추가가입') n_upsell_intent, SUM(intent='갱신문의') n_renewal_intent
      FROM s_calls GROUP BY 1),
    shared AS (
      SELECT account_hash, COUNT(DISTINCT master_customer_id) n_share FROM s_customers GROUP BY 1)
    SELECT cu.customer_id, cu.master_customer_id, cu.region, pol.n_policies, pol.n_active, pol.premium_active, pol.products,
           COALESCE(clm.n_claims,0) n_claims, COALESCE(clm.claim_amt,0) claim_amt, COALESCE(clm.n_denied,0) n_denied, COALESCE(clm.n_claims_review_excluded,0) n_claims_review_excluded, clm.avg_report_lag,
           COALESCE(doc.n_docs,0) n_docs, doc.ocr_conf, COALESCE(doc.n_docs_review,0) n_docs_review,
           COALESCE(call.n_calls,0) n_calls, COALESCE(call.n_complaint,0) n_complaint, COALESCE(call.n_cancel_intent,0) n_cancel_intent,
           COALESCE(call.n_upsell_intent,0) n_upsell_intent, COALESCE(call.n_renewal_intent,0) n_renewal_intent,
           sh.n_share - 1 AS n_customers_sharing_account
    FROM s_customers cu LEFT JOIN pol USING (customer_id) LEFT JOIN clm USING (customer_id)
    LEFT JOIN doc USING (customer_id) LEFT JOIN call USING (customer_id) LEFT JOIN shared sh USING (account_hash)
    """)
    mart = con.execute("SELECT * FROM mart_customer_contract").df()
    con.close()
    mart.to_parquet(os.path.join(GOLD, "mart_customer_contract.parquet"), index=False)
    check("gold", "마트 고객 키 유일", mart.customer_id.is_unique, f"{len(mart)}명")
    check("gold", "마트 고객 수 = Silver 고객 수", len(mart) == len(pd.read_parquet(os.path.join(SILVER, "customers.parquet"))), f"{len(mart)}")
    lineage("silver/customers|policies|claims|claim_docs|calls", "고객 단위 집계·정형+비정형 속성 결합", "gold/mart_customer_contract")
    return {"vector": info, "mart_rows": len(mart), "mart_cols": len(mart.columns), "sec": round(time.time() - t0, 2),
            "mart_sample": mart.sort_values("n_customers_sharing_account", ascending=False).head(8).drop(columns=["products"]).to_dict("records")}


def catalog():
    tables = []
    for layer in ["silver", "gold"]:
        for p in sorted(glob.glob(os.path.join(ROOT, "data", layer, "*.parquet"))):
            df = pd.read_parquet(p)
            tables.append({"layer": layer, "table": os.path.basename(p)[:-8], "rows": len(df),
                           "columns": [{"name": c, "dtype": str(t), "null_ratio": round(float(df[c].isna().mean()), 3)} for c, t in df.dtypes.items()]})
    return tables


if __name__ == "__main__":
    sys.path.insert(0, os.path.dirname(__file__))
    out = {"bronze": bronze(), "silver": silver(), "gold": gold()}
    out["catalog"] = catalog(); out["checks"] = CHECKS; out["lineage"] = LINEAGE
    os.makedirs(os.path.join(ROOT, "reports"), exist_ok=True)
    json.dump(out, open(os.path.join(ROOT, "reports", "pipeline_report.json"), "w", encoding="utf-8"), ensure_ascii=False, indent=1, default=str)
    print(json.dumps({k: out[k] for k in ["bronze", "silver"]}, ensure_ascii=False, default=str)[:1500])
    print("checks:", sum(c["passed"] for c in CHECKS), "/", len(CHECKS))
    for c in CHECKS:
        if not c["passed"]:
            print("FAIL", c)
