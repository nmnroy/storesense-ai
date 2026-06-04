"""Event sink: write the event stream to JSONL and/or POST it to the Intelligence
API in idempotent batches (<=500, matching the ingest contract)."""
from __future__ import annotations

import json
import sys
import time
import urllib.request


class EventSink:
    def __init__(self, out_path: str | None = None, api_url: str | None = None,
                 batch_size: int = 500):
        self.out_path = out_path
        self.api_url = api_url.rstrip("/") + "/events/ingest" if api_url else None
        self.batch_size = batch_size
        self._fh = open(out_path, "w") if out_path else None
        self.written = 0

    def write(self, events: list[dict]):
        if self._fh:
            for e in events:
                self._fh.write(json.dumps(e) + "\n")
            self._fh.flush()
        self.written += len(events)

    def post(self, events: list[dict]) -> dict:
        if not self.api_url:
            return {}
        totals = {"accepted": 0, "duplicates": 0, "rejected": 0}
        for i in range(0, len(events), self.batch_size):
            batch = events[i:i + self.batch_size]
            data = json.dumps({"events": batch}).encode()
            req = urllib.request.Request(
                self.api_url, data=data, headers={"Content-Type": "application/json"})
            for attempt in range(8):
                try:
                    with urllib.request.urlopen(req, timeout=30) as resp:
                        r = json.loads(resp.read())
                    for k in totals:
                        totals[k] += r.get(k, 0)
                    break
                except Exception as exc:
                    if attempt == 7:
                        raise
                    print(f"  ingest retry {attempt+1}: {exc}", file=sys.stderr)
                    time.sleep(2)
        return totals

    def close(self):
        if self._fh:
            self._fh.close()
