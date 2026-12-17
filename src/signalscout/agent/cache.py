"""Content-addressed JSON cache: hashing the inputs makes reruns free and repeatable."""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

from signalscout.config import data_dir


def cached(namespace: str, key: dict, fn: Callable[[], Any]) -> Any:
    h = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:24]
    p = Path(data_dir()) / "cache" / namespace / f"{h}.json"
    if p.exists():
        return json.loads(p.read_text())["value"]
    value = fn()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"key": key, "value": value}))
    return value
