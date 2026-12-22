"""A small simulated e-commerce data platform (the system being investigated).

source_orders -> [ingest_orders] -> raw_orders -> [transform_orders] -> stg_orders
-> [build_revenue] -> mart_hourly.  One tick = one business hour.

This module is the ONLY code that writes to the database. The agent never imports it.
"""
import json
import math
import random
import sqlite3
from datetime import datetime, timedelta

START = datetime(2026, 12, 1)
REGIONS = ["North", "South", "East", "West"]
METHODS = ["UPI", "CARD", "COD"]

FAULTS = {
    "healthy": "No fault",
    "schema_drift": "Source renames a column",
    "ingestion_failure": "Ingestion job keeps failing",
    "duplicate_load": "Retry loads rows twice",
    "transform_regression": "Bad transform deployment",
    "unit_change": "Amounts switch from rupees to paise",
    "upstream_outage": "Payment outage in one region",
    "silent_delete": "Unexplained row loss (no logs)",
}

SCHEMA = """
CREATE TABLE source_orders(order_id TEXT, hour INT, region TEXT, method TEXT, amount REAL, status TEXT);
CREATE TABLE raw_orders(order_id TEXT, hour INT, region TEXT, method TEXT, amount REAL, status TEXT);
CREATE TABLE stg_orders(order_id TEXT, hour INT, region TEXT, method TEXT, amount REAL);
CREATE TABLE mart_hourly(hour INT PRIMARY KEY, orders INT, revenue REAL);
CREATE TABLE pipeline_runs(id INTEGER PRIMARY KEY, hour INT, job TEXT, status TEXT, attempt INT,
                           rows_in INT, rows_out INT, error TEXT);
CREATE TABLE logs(id INTEGER PRIMARY KEY, hour INT, component TEXT, level TEXT, message TEXT);
CREATE TABLE deployments(id INTEGER PRIMARY KEY, hour INT, component TEXT, version TEXT, summary TEXT);
CREATE TABLE schema_changes(id INTEGER PRIMARY KEY, hour INT, table_name TEXT, change TEXT);
CREATE INDEX ix_s ON source_orders(hour);
CREATE INDEX ix_r ON raw_orders(hour);
CREATE INDEX ix_t ON stg_orders(hour);
"""


def label(hour):
    return (START + timedelta(hours=hour)).strftime("%d %b %H:00")


class Platform:
    def __init__(self, path, seed=7, history_hours=14 * 24):
        self.path = str(path)
        self.rng = random.Random(seed)
        self.hour = 0
        self.fault = "healthy"
        self.fault_start = None
        self.bad_region = None
        with self._db() as db:
            for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
                db.execute(f"DROP TABLE {name}")
            db.executescript(SCHEMA)
            for _ in range(history_hours):
                self._tick(db)

    def _db(self):
        return _Closing(sqlite3.connect(self.path, timeout=10))

    def inject(self, fault):
        if fault not in FAULTS:
            raise ValueError(f"unknown fault: {fault}")
        self.fault = fault
        self.fault_start = None if fault == "healthy" else self.hour
        self.bad_region = self.rng.choice(REGIONS)

    def tick(self, n=1):
        with self._db() as db:
            for _ in range(n):
                self._tick(db)

    def _log(self, db, component, level, message):
        db.execute("INSERT INTO logs(hour,component,level,message) VALUES(?,?,?,?)",
                   (self.hour, component, level, message))

    def _deploy(self, db, component, summary):
        version = f"v{self.rng.randint(2, 9)}.{self.rng.randint(0, 20)}.{self.rng.randint(0, 9)}"
        db.execute("INSERT INTO deployments(hour,component,version,summary) VALUES(?,?,?,?)",
                   (self.hour, component, version, summary))

    def _run(self, db, job, status, rows_in, rows_out, attempt=1, error=None):
        db.execute("INSERT INTO pipeline_runs(hour,job,status,attempt,rows_in,rows_out,error) "
                   "VALUES(?,?,?,?,?,?,?)", (self.hour, job, status, attempt, rows_in, rows_out, error))

    def _tick(self, db):
        h, rng = self.hour, self.rng
        active = self.fault if self.fault_start is not None else "healthy"
        first = h == self.fault_start

        # Background noise: unrelated deployments and warnings that a good agent must ignore.
        if rng.random() < 0.04:
            self._deploy(db, rng.choice(["recommendation-service", "web-ui", "search-service"]),
                         "Routine release")
        if rng.random() < 0.06:
            self._log(db, rng.choice(["web-ui", "ingest_orders", "transform_orders"]), "WARN",
                      rng.choice(["Slow response from cache", "Memory usage at 71%", "GC pause 420ms"]))

        if first:
            if active == "schema_drift":
                self._deploy(db, "checkout-service", "Refactor order payload")
                db.execute("INSERT INTO schema_changes(hour,table_name,change) VALUES(?,?,?)",
                           (h, "source_orders", "column 'amount' renamed to 'total_amount'"))
            elif active == "transform_regression":
                self._deploy(db, "transform_orders", "Tighten order status and payment filters")
            elif active == "unit_change":
                self._deploy(db, "checkout-service", "Migrate payment amounts to minor units (paise)")

        # Source system
        base = 200 + 90 * math.sin((h % 24 - 8) / 24 * 2 * math.pi)
        source = []
        for i in range(int(base * rng.uniform(0.93, 1.07))):
            region = rng.choice(REGIONS)
            if active == "upstream_outage" and region == self.bad_region and rng.random() < 0.95:
                continue
            amount = round(rng.uniform(100, 1500), 2)
            if active == "unit_change":
                amount = round(amount * 100, 2)
            status = "CANCELLED" if rng.random() < 0.05 else "PAID"
            source.append((f"O{h:05d}-{i:04d}", h, region, rng.choice(METHODS), amount, status))
        db.executemany("INSERT INTO source_orders VALUES(?,?,?,?,?,?)", source)
        if active == "upstream_outage":
            self._log(db, "payment-gateway", "ERROR",
                      f"503 Service Unavailable for checkout requests from region {self.bad_region}")

        # Ingestion
        raw = list(source)
        if active == "ingestion_failure":
            raw = []
            err = "401 Unauthorized: source API token expired"
            self._log(db, "ingest_orders", "ERROR", err)
            self._run(db, "ingest_orders", "failed", len(source), 0, 3, err)
        elif active == "duplicate_load":
            raw = source + source[: int(len(source) * 0.8)]
            self._log(db, "ingest_orders", "WARN",
                      "Write timeout after partial commit; retrying full batch")
            self._run(db, "ingest_orders", "success", len(source), len(raw), 2)
        else:
            if active == "schema_drift":
                raw = [r[:4] + (None,) + r[5:] for r in source]
                self._log(db, "ingest_orders", "WARN",
                          "Field 'amount' not found in payload; writing NULL")
            self._run(db, "ingest_orders", "success", len(source), len(raw))
        db.executemany("INSERT INTO raw_orders VALUES(?,?,?,?,?,?)", raw)

        # Transform
        stg = [r[:5] for r in raw if r[5] == "PAID"]
        if active == "transform_regression":
            stg = [r for r in stg if r[3] == "CARD"]
        elif active == "silent_delete":
            stg = [r for r in stg if rng.random() < 0.5]
        db.executemany("INSERT INTO stg_orders VALUES(?,?,?,?,?)", stg)
        self._run(db, "transform_orders", "success", len(raw), len(stg))

        # Mart
        revenue = round(sum(r[4] or 0 for r in stg), 2)
        db.execute("INSERT INTO mart_hourly VALUES(?,?,?)", (h, len(stg), revenue))
        self._run(db, "build_revenue", "success", len(stg), 1)
        self.hour += 1


class _Closing:
    """sqlite3's own context manager commits but does not close; this does both."""
    def __init__(self, conn):
        self.conn = conn

    def __enter__(self):
        return self.conn

    def __exit__(self, exc_type, *_):
        if exc_type is None:
            self.conn.commit()
        self.conn.close()
