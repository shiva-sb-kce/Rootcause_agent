"""Live dashboard:  python app.py  then open http://127.0.0.1:8000

The simulator keeps producing hourly data; the agent watches it and diagnoses
any abnormal signal. The fault buttons control the SIMULATOR, not the agent.
"""
import json
import shutil
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from rca.agent import diagnose
from rca.llm_agent import configured, diagnose_with_llm
from rca.simulator import FAULTS, Platform, label
from rca.tools import ReadOnlyPlatform

PAGE = Path(__file__).parent / "web" / "index.html"
TMP = Path(tempfile.mkdtemp(prefix="rca-"))
LOCK = threading.Lock()
TICK_SECONDS, FREEZE_AFTER = 3, 6


class State:
    def __init__(self):
        self.platform = Platform(TMP / "platform.db")
        self.report = diagnose(self.platform.path)

    def advance(self):
        p = self.platform
        if p.fault_start is not None and p.hour - p.fault_start >= FREEZE_AFTER:
            return  # keep the incident on screen
        p.tick()
        self.report = diagnose(p.path)

    def view(self):
        ro = ReadOnlyPlatform(self.platform.path)
        try:
            rows = ro.hourly_metrics(ro.latest_hour() - 47)
        finally:
            ro.close()
        return {"faults": FAULTS, "fault": self.platform.fault, "llm": configured(),
                "series": [{"t": label(r["hour"]), "revenue": r["revenue"]} for r in rows],
                "report": self.report}


STATE = None


def clock():
    while True:
        time.sleep(TICK_SECONDS)
        with LOCK:
            STATE.advance()


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def send(self, body, kind="application/json", status=200):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        if self.path == "/":
            return self.send(PAGE.read_bytes(), "text/html; charset=utf-8")
        if self.path == "/api/state":
            with LOCK:
                view = STATE.view()
            return self.send(view)
        self.send({"error": "not found"}, status=404)

    def do_POST(self):
        global STATE
        # A custom header blocks other websites from triggering these actions.
        if self.headers.get("X-Demo") != "1":
            return self.send({"error": "forbidden"}, status=403)
        _, _, action = self.path.partition("/api/")
        if action.startswith("inject/") and action[7:] in FAULTS:
            with LOCK:
                STATE = State()  # fresh healthy platform, then break it
                STATE.platform.inject(action[7:])
                STATE.advance()
            return self.send({"ok": True})
        if action == "llm" and configured():
            snapshot = TMP / "snapshot.db"
            with LOCK:
                shutil.copy(STATE.platform.path, snapshot)
            return self.send(diagnose_with_llm(snapshot))  # slow, so run outside the lock
        self.send({"error": "bad request"}, status=400)


def main(port=8000):
    global STATE
    print("Creating 14 days of history...")
    STATE = State()
    threading.Thread(target=clock, daemon=True).start()
    print(f"Open http://127.0.0.1:{port}")
    ThreadingHTTPServer(("127.0.0.1", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
