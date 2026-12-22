"""Read-only investigation tools. Every query the agent makes goes through here.

Read-only is enforced twice: the file is opened with mode=ro, and an SQLite
authorizer rejects every operation other than reading.
"""
import sqlite3
from pathlib import Path

ALLOWED = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION,
           getattr(sqlite3, "SQLITE_RECURSIVE", 33)}
BLOCKED_FUNCTIONS = {"load_extension"}


def _authorize(action, arg1, arg2, *_):
    if action not in ALLOWED or (action == sqlite3.SQLITE_FUNCTION and arg2 in BLOCKED_FUNCTIONS):
        return sqlite3.SQLITE_DENY
    return sqlite3.SQLITE_OK


class ReadOnlyPlatform:
    def __init__(self, path):
        uri = Path(path).resolve().as_uri() + "?mode=ro"
        self.db = sqlite3.connect(uri, uri=True, timeout=10, check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.set_authorizer(_authorize)

    def close(self):
        self.db.close()

    def run_sql(self, query, params=(), limit=200):
        steps = [0]

        def budget():  # abort runaway queries
            steps[0] += 1
            return steps[0] > 5000

        self.db.set_progress_handler(budget, 10_000)
        return [dict(r) for r in self.db.execute(query, params).fetchmany(limit)]

    def latest_hour(self):
        return self.run_sql("SELECT MAX(hour) AS h FROM mart_hourly")[0]["h"]

    def hourly_metrics(self, since=0):
        """One row per hour with counts at every layer of the lineage."""
        q = """
        WITH s AS (SELECT hour, COUNT(*) n, SUM(status='PAID') paid, AVG(amount) aov
                   FROM source_orders WHERE hour>=:h GROUP BY hour),
             r AS (SELECT hour, COUNT(*) n, COUNT(DISTINCT order_id) uniq,
                          SUM(amount IS NULL) nulls, SUM(status='PAID') paid
                   FROM raw_orders WHERE hour>=:h GROUP BY hour),
             t AS (SELECT hour, COUNT(*) n, TOTAL(amount) rev FROM stg_orders
                   WHERE hour>=:h GROUP BY hour)
        SELECT m.hour, m.revenue, m.orders, s.n source_rows, s.aov source_aov,
               COALESCE(r.n,0) raw_rows, COALESCE(r.uniq,0) raw_unique,
               COALESCE(r.nulls,0) raw_nulls, COALESCE(r.paid,0) raw_paid,
               COALESCE(t.n,0) stg_rows, COALESCE(t.rev,0) stg_revenue
        FROM mart_hourly m JOIN s USING(hour) LEFT JOIN r USING(hour) LEFT JOIN t USING(hour)
        WHERE m.hour>=:h ORDER BY m.hour"""
        rows = self.run_sql(q, {"h": since}, limit=100_000)
        regions = {}
        for r in self.run_sql("SELECT hour, region, COUNT(*) n FROM source_orders WHERE hour>=? "
                              "GROUP BY hour, region", (since,), limit=500_000):
            regions.setdefault(r["hour"], {})[r["region"]] = r["n"]
        for row in rows:  # a region with no orders must still appear, as zero
            row["regions"] = {k: regions.get(row["hour"], {}).get(k, 0)
                              for k in ("North", "South", "East", "West")}
        return rows

    def region_counts(self, hour_from, hour_to):
        return {r["region"]: r["n"] for r in self.run_sql(
            "SELECT region, COUNT(*) n FROM source_orders WHERE hour BETWEEN ? AND ? GROUP BY region",
            (hour_from, hour_to))}

    def pipeline_runs(self, since, job=None):
        return self.run_sql("SELECT * FROM pipeline_runs WHERE hour>=? AND (? IS NULL OR job=?) "
                            "AND (status!='success' OR attempt>1) ORDER BY id", (since, job, job))

    def logs(self, since, component=None):
        return self.run_sql("SELECT * FROM logs WHERE hour>=? AND (? IS NULL OR component=?) "
                            "ORDER BY id DESC", (since, component, component), limit=40)

    def deployments(self, since):
        return self.run_sql("SELECT * FROM deployments WHERE hour>=? ORDER BY id", (since,))

    def schema_changes(self, since):
        return self.run_sql("SELECT * FROM schema_changes WHERE hour>=? ORDER BY id", (since,))
