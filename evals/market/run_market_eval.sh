#!/usr/bin/env bash
# Market-mode eval: runs the fake Sim Hours market (tests/fake_market.py, this version's copy) against the agent
# code of a given commit, k times, and checks the cases the graded runs taught us. Model off (code paths only).
# usage: evals/market/run_market_eval.sh <commit> <k> <out.json>
set -u
COMMIT=$1; K=$2; OUT=$3
HERE=$(cd "$(dirname "$0")/../.." && pwd)
WT=/tmp/wt_$COMMIT
rm -rf "$WT"; git -C "$HERE" worktree add -f "$WT" "$COMMIT" >/dev/null 2>&1
cp "$HERE/tests/fake_market.py" "$HERE/tests/run_fake_market.py" "$WT/tests/"
export FAKE_BLACKOUT=1 FAKE_P1_WEEK=week-4 FAKE_SIZE=1 FAKE_APPROVER=lead FAKE_ASK_S=0.3 OPENROUTER_API_KEY=
echo "[" > "$OUT"
for i in $(seq 1 "$K"); do
  pkill -f "fake_market.py 8766" >/dev/null 2>&1; sleep 1
  rm -rf "$WT/work" "$WT/data"; mkdir -p "$WT/work"
  (cd "$WT" && python3 tests/fake_market.py 8766 > /tmp/fake_market_eval.log 2>&1 &)
  sleep 3
  (cd "$WT" && timeout 600 python3 tests/run_fake_market.py > "/tmp/eval_${COMMIT}_$i.log" 2>&1)
  python3 "$HERE/evals/market/check_market_run.py" "$WT/work/fake_market.json" "$COMMIT" "$i" >> "$OUT"
  [ "$i" -lt "$K" ] && echo "," >> "$OUT"
done
echo "]" >> "$OUT"
pkill -f "fake_market.py 8766" >/dev/null 2>&1
git -C "$HERE" worktree remove --force "$WT" >/dev/null 2>&1
