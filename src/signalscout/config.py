from __future__ import annotations

import json
import logging
import os
import uuid
from functools import lru_cache
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[2]
RUN_ID = os.environ.get("SIGNALSCOUT_RUN_ID", uuid.uuid4().hex[:12])


@lru_cache
def settings(path: str | None = None) -> dict:
    p = Path(path or os.environ.get("SIGNALSCOUT_CONFIG", ROOT / "configs" / "settings.yaml"))
    return yaml.safe_load(p.read_text())


def data_dir() -> Path:
    return ROOT / settings()["data_dir"]


def db_path() -> Path:
    return ROOT / settings()["db_path"]


class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload = {"ts": self.formatTime(record), "level": record.levelname,
                   "logger": record.name, "run_id": RUN_ID, "msg": record.getMessage()}
        payload.update(getattr(record, "extra_fields", {}))
        return json.dumps(payload)


def get_logger(name: str) -> logging.Logger:
    log = logging.getLogger(name)
    if not log.handlers:
        h = logging.StreamHandler()
        h.setFormatter(JsonFormatter())
        log.addHandler(h)
        log.setLevel(logging.INFO)
        log.propagate = False
    return log
