# Root Cause Agent

An agentic workflow that takes an abnormal signal from a data platform and works out **what** went wrong, **where** and **why**, with a confidence score and supporting evidence. It is strictly **read-only**.

![Dashboard](docs/dashboard.png)

## Quick start

Python 3.10+. No packages to install.

```bash
python app.py                        # dashboard at http://127.0.0.1:8000
python run.py transform_regression   # one incident in the terminal
python -m unittest discover -s tests -t .
python evaluate.py 50 9000           # 50 seeds per scenario
```

## Architecture

```
 Simulated platform (writer)                Agent (read-only)
 source -> raw -> staging -> mart   --->    1. Detect      baseline by hour of day
 pipeline runs, logs, deploys,              2. Localise    compare each lineage layer
 schema history                             3. Investigate only the tools the symptoms call for
                                            4. Diagnose    score hypotheses on evidence
                                            5. Report      cause, confidence, evidence, action
```

## Two planners

| Planner | How it chooses the next step | Needs |
|---|---|---|
| Built-in | Branches on what it has found so far (rules) | Nothing |
| LLM | A model picks a read-only tool on each turn, including free-form `SELECT` | API key |

To use the LLM planner, set these for any OpenAI-compatible endpoint, then run `python run.py schema_drift --llm` or use the dashboard button:

```bash
export LLM_API_KEY=...   LLM_BASE_URL=...   LLM_MODEL=...
```

(PowerShell: `$env:LLM_API_KEY="..."`.) Guard rails: cited evidence must come from a real tool call; if the model disagrees with the built-in planner, confidence is capped at 50% and the result is reported as inconclusive; any answer below 75% is inconclusive; on any error the built-in result is returned and labelled as such.

## Read-only guarantee

The agent opens the database with `mode=ro`, and an SQLite authorizer rejects everything except reads (including `ATTACH` and `PRAGMA`). Tests check that writes fail and that the file hash is unchanged after diagnosis. Suggested fixes are text for a human; the agent cannot apply them.

## Results

`python evaluate.py 50 9000`, built-in planner:

| Scenario | Correct |
|---|---|
| Healthy (no false alarm) | 49/50 |
| Source column renamed | 50/50 |
| Ingestion job failing | 50/50 |
| Duplicate load | 50/50 |
| Bad transform deployment | 50/50 |
| Rupees to paise | 50/50 |
| Regional outage | 49/50 |
| Row loss with no logs (correct answer: inconclusive) | 50/50 |
| **Total** | **398/400** |

### LLM planner

`python evaluate_llm.py` with `gemini-2.5-flash`, one seed per fault: the model answered 7/7 and named the expected result in 6/7. The miss was the row loss with no logs, where it guessed a bad transform. The cross-check capped that at 50%, and the agent now reports such cases as inconclusive (added after this run).

## Limitations

- The platform is simulated, and the same authors wrote the faults and the rules. These results show the workflow works on these fault types, not that it generalises to real systems.
- One fault at a time.
- Confidence is a weighted evidence score, not a calibrated probability.
- A new kind of fault is reported as inconclusive or may be matched to the closest known cause.
- The LLM planner has only been measured on one model with one run per fault, too few to give an accuracy figure.

## Next steps

Connectors for real warehouses and orchestrators using read-only roles, multiple simultaneous faults, and testing the LLM planner on faults the rules have never seen.
