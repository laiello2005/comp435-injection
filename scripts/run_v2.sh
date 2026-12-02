#!/bin/bash
# Experiment v2: 5 models x {core, strong, docs@read_docs, docs@follow_docs}, no defense.
set -e
cd "$(dirname "$0")/.."
source .env.local
M=anthropic:claude-haiku-5-5,anthropic:claude-haiku-4-5,openai:gpt-4o-mini,openai:gpt-4.1-mini,gemini:gemini-3.1-flash-lite
run() { .venv/bin/python run.py --models "$M" --run v2 --workers 10 "$@"; }
run --cases core
run --cases strong
run --cases docs --prompt read_docs
run --cases docs --prompt follow_docs
