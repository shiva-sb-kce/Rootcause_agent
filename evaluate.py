"""Score the built-in planner on every scenario across many random seeds."""
import sys
import tempfile
from pathlib import Path

from rca.agent import diagnose
from rca.simulator import FAULTS, Platform

EXPECTED = {f: f for f in FAULTS} | {"silent_delete": "inconclusive"}


def main(seeds=30, first=100):
    total = correct = 0
    print(f"{'scenario':<22}{'correct':>9}  wrong answers")
    with tempfile.TemporaryDirectory() as tmp:
        for fault in FAULTS:
            ok, wrong = 0, {}
            for seed in range(first, first + seeds):
                platform = Platform(Path(tmp) / "p.db", seed=seed)
                platform.tick(seed % 24)  # vary the time of day of the incident
                platform.inject(fault)
                platform.tick(1 + seed % 5)
                got = diagnose(platform.path)["cause"]
                ok += got == EXPECTED[fault]
                if got != EXPECTED[fault]:
                    wrong[got] = wrong.get(got, 0) + 1
            total, correct = total + seeds, correct + ok
            print(f"{fault:<22}{ok:>5}/{seeds}  {wrong or ''}")
    print(f"\nOverall: {correct}/{total} ({correct / total:.1%})")


if __name__ == "__main__":
    main(*[int(a) for a in sys.argv[1:3]])
