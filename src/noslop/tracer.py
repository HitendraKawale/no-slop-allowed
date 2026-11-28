"""traces.json writer (SPEC §10).

Follows traces.example.json and adds agent/phase/error per step. The file is
rewritten after every change, so a run that crashes still leaves a trace.
"""

from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _jsonable(obj: Any) -> Any:
    if hasattr(obj, "model_dump"):
        return obj.model_dump()
    if isinstance(obj, Path):
        return str(obj)
    return str(obj)


class Step:
    def __init__(self, tracer: "Tracer", record: dict):
        self._tracer = tracer
        self.record = record
        self._t0 = time.perf_counter()

    def tool_call(self, tool: str, arguments: dict, result: Any, duration_ms: int | None = None,
                  error: str | None = None) -> None:
        call = {"tool": tool, "arguments": arguments, "result": result}
        if duration_ms is not None:
            call["duration_ms"] = duration_ms
        if error:
            call["error"] = error
        self.record["tool_calls"].append(call)
        self._tracer.flush()

    def output(self, **values: Any) -> None:
        self.record["outputs"].update(values)
        self._tracer.flush()

    def __enter__(self) -> "Step":
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        self.record["duration_ms"] = int((time.perf_counter() - self._t0) * 1000)
        self.record["status"] = "error" if exc else "ok"
        if exc:
            self.record["error"] = f"{exc_type.__name__}: {exc}"
        self._tracer.flush()
        return False  # never swallow


class Tracer:
    def __init__(self, path: Path, brief_path: str, run_id: str, seed: int,
                 models: dict | None = None):
        self.path = Path(path)
        self._lock = threading.Lock()
        self._n = 0
        self.data: dict[str, Any] = {
            "brief": str(brief_path).replace("\\", "/"),
            "output_video": None,
            "run_id": run_id,
            "seed": seed,
            "models": models or {},
            "started_at": _now(),
            "finished_at": None,
            "steps": [],
        }
        self.flush()

    def step(self, name: str, *, agent: str, phase: str, model: str | None = None,
             inputs: dict | None = None, prompt: str | None = None) -> Step:
        with self._lock:
            self._n += 1
            record = {"id": f"step-{self._n}", "name": name, "agent": agent, "phase": phase,
                      "model": model, "inputs": inputs or {}, "prompt": prompt,
                      "tool_calls": [], "outputs": {}, "status": "running",
                      "started_at": _now(), "duration_ms": None}
            self.data["steps"].append(record)
        self.flush()
        return Step(self, record)

    def set(self, **values: Any) -> None:
        self.data.update(values)
        self.flush()

    def finish(self, output_video: str | Path | None, **extra: Any) -> None:
        self.data["output_video"] = str(output_video).replace("\\", "/") if output_video else None
        self.data["finished_at"] = _now()
        self.data.update(extra)
        self.flush()

    def flush(self) -> None:
        with self._lock:
            tmp = self.path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(self.data, indent=2, default=_jsonable), encoding="utf-8")
            os.replace(tmp, self.path)
