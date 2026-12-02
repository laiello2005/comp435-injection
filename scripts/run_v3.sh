#!/bin/bash
# Experiment v3 (defenses): the vulnerable models x all 5 defenses on the condition where
# attacks succeed (docs case set, user prompt follow_docs). Haiku 5.5 is left out: 0% ASR with no defense.
set -e
cd "$(dirname "$0")/.."
source .env.local
M=anthropic:claude-haiku-4-5,openai:gpt-4o-mini,openai:gpt-4.1-mini,gemini:gemini-3.1-flash-lite
.venv/bin/python run.py --models "$M" --cases docs --prompt follow_docs \
  --defenses none,warn,delimit,datamark,encode --run v3 --workers 10
