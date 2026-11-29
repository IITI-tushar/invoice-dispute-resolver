#!/bin/sh
# First start on an empty volume: build the database from the data pack.
# Later starts reuse it, so reviewer actions and AI reviews survive restarts.
set -e

if [ ! -f "$DATABASE_PATH" ]; then
    echo "No database at $DATABASE_PATH - seeding from $DATA_DIR"
    python backend/ingest/main.py
    python -m backend.pipeline.analyze
    # template text without GROQ_API_KEY; don't block startup if the LLM call fails
    python -m backend.pipeline.llm_review || echo "AI review failed - run it later from the UI"
fi

exec "$@"
