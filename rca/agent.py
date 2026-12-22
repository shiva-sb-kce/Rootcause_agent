"""The diagnosis workflow: detect -> localise -> investigate -> diagnose -> report.

This is the built-in (offline) planner. It chooses which tools to call based on
what it has found so far. rca/llm_agent.py adds an LLM-driven planner on top.

Confidence is an evidence score (sum of weighted checks), not a probability.
"""
from statistics import median

from .detector import scan
from .simulator import label
from .tools import ReadOnlyPlatform

CONFIRM_AT = 0.75

CAUSES = {
    "schema_drift": ("ingestion (source -> raw)", "A source column was renamed, so ingestion writes NULL amounts",
                     "Map the new column name in ingest_orders, add a schema contract check, then backfill."),
    "ingestion_failure": ("ingestion (source -> raw)", "The ingestion job is failing, so new orders never reach raw",
                          "Rotate or fix the source credential named in the error, then re-run the missed hours."),
    "duplicate_load": ("ingestion (source -> raw)", "A retry re-loaded rows that were already committed",
                       "Make the load idempotent (upsert on order_id), then de-duplicate the affected hours."),
    "transform_regression": ("transform (raw -> staging)", "A transform deployment is dropping valid orders",
                             "Roll back the transform deployment, then rebuild staging and the mart."),
    "unit_change": ("source system", "The source changed the unit of amounts (rupees to paise)",
                    "Convert to rupees at ingestion, add a range check, then correct the affected hours."),
    "upstream_outage": ("source system", "One region stopped sending orders; the pipeline itself is healthy",
                        "Escalate to the payment gateway owner. Do not change the data pipeline."),
}


class Investigation:
    def __init__(self, db_path):
        self.p = ReadOnlyPlatform(db_path)
        self.evidence, self.trace = [], []

    def step(self, stage, text):
        self.trace.append({"stage": stage, "text": text})

    def add(self, tool, finding):
        item = {"id": f"E{len(self.evidence) + 1}", "tool": tool, "finding": finding}
        self.evidence.append(item)
        self.step("investigate", f"{tool}: {finding}")
        return item["id"]

    def run(self):
        try:
            return self._run()
        finally:
            self.p.close()

    def _run(self):
        rows = self.p.hourly_metrics()
        incident = scan(rows)
        if not incident:
            self.step("detect", "Latest hour is within the normal range.")
            return self.report("healthy", None, 0.0, [], [])
        onset, sig = incident["onset"], incident["signal"]
        since = max(onset - 1, 0)
        self.step("detect", f"{sig['metric']} is {sig['change_pct']:+}% against normal, "
                            f"starting {label(onset)}.")
        bad = [r for r in rows if r["hour"] >= onset]
        base = [r for r in rows if onset - 14 * 24 <= r["hour"] < onset]

        def ratio(part, whole, data):
            total = sum(r[whole] for r in data)
            return sum(r[part] for r in data) / total if total else 0.0

        # 1. Localise: walk the lineage and find where the numbers first diverge.
        ingest = ratio("raw_unique", "source_rows", bad)
        dup = 1 - ratio("raw_unique", "raw_rows", bad) if sum(r["raw_rows"] for r in bad) else 0.0
        nulls = ratio("raw_nulls", "raw_rows", bad)
        keep, keep_base = ratio("stg_rows", "raw_paid", bad), ratio("stg_rows", "raw_paid", base)
        same_hours = {r["hour"] % 24 for r in bad}
        peers = [r for r in base if r["hour"] % 24 in same_hours]
        volume = (sum(r["source_rows"] for r in bad) / len(bad)) / median(r["source_rows"] for r in peers)
        aov = median(r["source_aov"] for r in bad) / median(r["source_aov"] for r in base)

        flags = {
            "ingest_gap": ingest < 0.9, "duplicates": dup > 0.05, "nulls": nulls > 0.2,
            "transform_loss": keep_base - keep > 0.1 and sum(r["raw_paid"] for r in bad) > 0,
            "source_drop": volume < 0.88, "amount_jump": aov > 10 or aov < 0.1,
        }
        self.add("compare_layers",
                 f"raw/source={ingest:.0%}, duplicate rows={dup:.0%}, NULL amounts={nulls:.0%}, "
                 f"staging keeps {keep:.0%} of paid rows (normal {keep_base:.0%}), "
                 f"source volume={volume:.0%} of normal, average amount x{aov:.1f}")
        symptom_id = self.evidence[-1]["id"]
        if not any(flags.values()):
            self.step("diagnose", "No layer shows a clear break.")
            return self.report("inconclusive", incident, 0.2, [symptom_id], [])

        # 2. Investigate only the hypotheses that the symptoms allow.
        candidates = []
        if flags["nulls"]:
            candidates.append(self.check_schema(since, onset, symptom_id))
        if flags["ingest_gap"]:
            candidates.append(self.check_ingestion(since, symptom_id))
        if flags["duplicates"]:
            candidates.append(self.check_duplicates(since, symptom_id))
        if flags["transform_loss"]:
            candidates.append(self.check_transform(since, onset, symptom_id))
        if flags["amount_jump"]:
            candidates.append(self.check_units(since, onset, symptom_id))
        if flags["source_drop"]:
            candidates.append(self.check_upstream(since, onset, incident, rows, symptom_id, flags))

        # 3. Decide.
        candidates.sort(key=lambda c: -c["score"])
        best = candidates[0]
        self.step("diagnose", "Hypothesis scores: " +
                  ", ".join(f"{c['cause']}={c['score']:.2f}" for c in candidates))
        if best["score"] < CONFIRM_AT:
            where = CAUSES[best["cause"]][0]
            return self.report("inconclusive", incident, best["score"], best["evidence"],
                               candidates, where=where)
        return self.report(best["cause"], incident, best["score"], best["evidence"], candidates)

    @staticmethod
    def hypothesis(cause, checks):
        """checks = [(weight, evidence_id or None)]"""
        return {"cause": cause, "score": min(0.97, sum(w for w, e in checks if e)),
                "evidence": sorted({e for _, e in checks if e}, key=lambda e: int(e[1:]))}

    def find(self, tool, items, predicate, describe):
        hit = next((i for i in items if predicate(i)), None)
        return self.add(tool, describe(hit)) if hit else None

    def near(self, items, onset, component):
        return [i for i in items if i["component"] == component and abs(i["hour"] - onset) <= 1]

    def log_hit(self, since, component, *words):
        return self.find("search_logs", self.p.logs(since, component),
                         lambda l: l["level"] != "INFO" and any(w in l["message"].lower() for w in words),
                         lambda l: f"{l['component']} {l['level']} at {label(l['hour'])}: {l['message']}")

    def deploy_hit(self, since, onset, component):
        return self.find("list_deployments", self.near(self.p.deployments(since), onset, component),
                         lambda d: True,
                         lambda d: f"{d['component']} {d['version']} deployed {label(d['hour'])}: {d['summary']}")

    def check_schema(self, since, onset, symptom):
        change = self.find("schema_history", self.p.schema_changes(since),
                           lambda c: abs(c["hour"] - onset) <= 1,
                           lambda c: f"{c['table_name']} at {label(c['hour'])}: {c['change']}")
        log = self.log_hit(since, "ingest_orders", "not found", "null")
        return self.hypothesis("schema_drift", [(0.45, symptom), (0.3, change), (0.22, log)])

    def check_ingestion(self, since, symptom):
        run = self.find("pipeline_runs", self.p.pipeline_runs(since, "ingest_orders"),
                        lambda r: r["status"] == "failed",
                        lambda r: f"ingest_orders failed at {label(r['hour'])} after {r['attempt']} attempts")
        log = self.log_hit(since, "ingest_orders", "unauthorized", "timeout", "refused", "expired")
        return self.hypothesis("ingestion_failure", [(0.45, symptom), (0.3, run), (0.22, log)])

    def check_duplicates(self, since, symptom):
        run = self.find("pipeline_runs", self.p.pipeline_runs(since, "ingest_orders"),
                        lambda r: r["attempt"] > 1 and r["rows_out"] > r["rows_in"],
                        lambda r: f"attempt {r['attempt']} wrote {r['rows_out']} rows from {r['rows_in']}")
        log = self.log_hit(since, "ingest_orders", "retry")
        return self.hypothesis("duplicate_load", [(0.45, symptom), (0.3, run), (0.22, log)])

    def check_transform(self, since, onset, symptom):
        deploy = self.deploy_hit(since, onset, "transform_orders")
        if not deploy:
            self.add("list_deployments", "No transform_orders deployment near the onset")
        return self.hypothesis("transform_regression", [(0.5, symptom), (0.4, deploy)])

    def check_units(self, since, onset, symptom):
        deploy = self.deploy_hit(since, onset, "checkout-service")
        return self.hypothesis("unit_change", [(0.6, symptom), (0.3, deploy)])

    def check_upstream(self, since, onset, incident, rows, symptom, flags):
        now = self.p.region_counts(onset, incident["latest"])
        before = {}
        for day in range(1, 8):
            for k, v in self.p.region_counts(onset - 24 * day, incident["latest"] - 24 * day).items():
                before[k] = before.get(k, 0) + v / 7
        region, left = min(((k, now.get(k, 0) / v) for k, v in before.items()), key=lambda x: x[1])
        concentrated = None
        if left < 0.5:
            concentrated = self.add("breakdown_by_region", f"{region} is at {left:.0%} of normal volume")
        log = self.log_hit(since, "payment-gateway", "503", "unavailable", "timeout")
        intact = None if (flags["ingest_gap"] or flags["transform_loss"]) else symptom
        return self.hypothesis("upstream_outage",
                               [(0.3, intact), (0.35, concentrated), (0.3, log)])

    def report(self, cause, incident, score, evidence_ids, candidates, where=None):
        if cause in CAUSES:
            where, why, action = CAUSES[cause]
            what = f"{incident['signal']['metric']} is {incident['signal']['change_pct']:+}% off normal"
        elif cause == "healthy":
            what, where, why, action = "No anomaly", "-", "All signals are within range", "No action needed."
        else:
            what = f"{incident['signal']['metric']} is {incident['signal']['change_pct']:+}% off normal"
            where = where or "unknown"
            why = "The cause is not proven by the available evidence"
            action = "A person should check access and audit logs for the affected layer."
        level = "-" if cause == "healthy" else (
            "high" if score >= 0.85 else "medium" if score >= CONFIRM_AT else "low")
        return {"cause": cause, "what": what, "where": where, "why": why,
                "confidence": round(score, 2), "confidence_level": level, "action": action,
                "onset": label(incident["onset"]) if incident else None,
                "evidence": [e for e in self.evidence if e["id"] in evidence_ids],
                "alternatives": [{"cause": c["cause"], "score": round(c["score"], 2)}
                                 for c in candidates if c["cause"] != cause],
                "trace": self.trace, "planner": "built-in"}


def diagnose(db_path):
    return Investigation(db_path).run()
