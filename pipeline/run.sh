#!/usr/bin/env bash
# Process the CCTV clips for one or both stores into prescribed-schema events.
# Usage:
#   ./pipeline/run.sh                       # both stores -> data/events_<store>.jsonl
#   STORE=ST1008 ./pipeline/run.sh          # just Store 1
#   API_URL=http://localhost:8000 ./pipeline/run.sh   # also POST to the API
#   CLIPS_DIR="/path/to/Store 1" STORE=ST1008 ./pipeline/run.sh
set -euo pipefail
cd "$(dirname "$0")/.."

STORE="${STORE:-all}"
STRIDE="${STRIDE:-3}"

echo "[run.sh] store=$STORE stride=$STRIDE"
python -m pipeline.run \
  --store-code "$STORE" \
  --stride "$STRIDE" \
  ${CLIPS_DIR:+--clips-dir "$CLIPS_DIR"} \
  ${API_URL:+--api "$API_URL"} \
  ${MAX_FRAMES:+--max-frames "$MAX_FRAMES"}

echo "[run.sh] done"
