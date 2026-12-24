"""One JSON line per event, so that every answer can be explained afterwards."""

import json
import threading
import time
from pathlib import Path
from typing import Any

_lock = threading.Lock()


class Trace:
    def __init__(self, folder: Path, trace_id: str):
        self.path = folder / f"{time.strftime('%Y-%m-%d')}.jsonl"
        self.trace_id = trace_id

    def write(self, event: str, **data: Any) -> None:
        record = {"trace_id": self.trace_id, "time": time.time(), "event": event, **data}
        line = json.dumps(record, ensure_ascii=False, default=str)
        with _lock, self.path.open("a", encoding="utf-8") as file:
            file.write(line + "\n")
