"""Run the LLM planner on every fault scenario:  python evaluate_llm.py

Pauses between calls to stay within free-tier rate limits. Takes a few minutes.
"""
import tempfile
import time
import urllib.error
from pathlib import Path

from rca.llm_agent import chat, configured, diagnose_with_llm
from rca.simulator import FAULTS, Platform

PAUSE = 7  # seconds between model calls


def paced_chat(messages):
    for attempt in range(4):
        time.sleep(PAUSE)
        try:
            return chat(messages)
        except urllib.error.HTTPError as exc:
            if exc.code not in (429, 500, 503) or attempt == 3:
                raise
            time.sleep(30)


def main():
    if not configured():
        raise SystemExit("set LLM_API_KEY, LLM_BASE_URL and LLM_MODEL first")
    correct = answered = 0
    faults = [f for f in FAULTS if f != "healthy"]  # healthy never calls the model
    with tempfile.TemporaryDirectory() as tmp:
        for fault in faults:
            platform = Platform(Path(tmp) / "p.db", seed=7)
            platform.inject(fault)
            platform.tick(3)
            r = diagnose_with_llm(platform.path, chat_fn=paced_chat)
            expected = "inconclusive" if fault == "silent_delete" else fault
            if not r["planner"].startswith("LLM "):
                print(f"{fault:<22} NO ANSWER  {r['planner']}", flush=True)
                continue
            answered += 1
            correct += r["cause"] == expected
            print(f"{fault:<22} {'OK   ' if r['cause'] == expected else 'WRONG'}  "
                  f"got={r['cause']}  confidence={r['confidence']}", flush=True)
    print(f"\nModel answered {answered}/{len(faults)}, correct {correct}/{answered}")


if __name__ == "__main__":
    main()
