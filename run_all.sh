#!/usr/bin/env bash
# 전체 재현: 샘플 데이터 생성 → Medallion 파이프라인 → RAG 평가 → Graph DB → 운영 과제(약관 버전·OCR 검증·증분 색인·품질 게이트) → 대시보드
set -euo pipefail
cd "$(dirname "$0")"
python src/gen_data.py data/raw
python src/pipeline.py .
python src/rag.py .
python src/graph.py .
python src/gen_ops.py data/raw
python src/ops.py .
python src/quality_gate.py .
python src/kpi.py .
python src/build_dashboard.py .
python src/build_search.py .
echo "완료: reports/dashboard.html, reports/search.html"
