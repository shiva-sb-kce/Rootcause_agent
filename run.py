"""Command line demo:  python run.py schema_drift   (add --llm to use a model)"""
import argparse
import tempfile
from pathlib import Path

from rca.agent import diagnose
from rca.llm_agent import configured, diagnose_with_llm
from rca.simulator import FAULTS, Platform


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("fault", choices=list(FAULTS))
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--llm", action="store_true")
    args = ap.parse_args()
    if args.llm and not configured():
        ap.error("set LLM_API_KEY, LLM_BASE_URL and LLM_MODEL first")
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "platform.db"
        platform = Platform(db, seed=args.seed)
        platform.inject(args.fault)
        platform.tick(3)
        r = (diagnose_with_llm if args.llm else diagnose)(db)
    for t in r["trace"]:
        print(f"[{t['stage']:>11}] {t['text']}")
    print(f"\nWHAT       {r['what']}\nWHERE      {r['where']}\nWHY        {r['why']}")
    print(f"CAUSE      {r['cause']}\nCONFIDENCE {r['confidence']} ({r['confidence_level']})")
    print(f"ACTION     {r['action']}\nPLANNER    {r['planner']}")


if __name__ == "__main__":
    main()
