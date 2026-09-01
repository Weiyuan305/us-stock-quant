from __future__ import annotations

import json
import logging
import re
import zipfile
from datetime import UTC, datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path
from uuid import uuid4

_SENSITIVE_KEY = re.compile(
    r"(?i)(api[_-]?key|secret|token|authorization|balance|prompt|request_payload)"
)
_SECRET_PATTERN = re.compile(r"(?:sk-[A-Za-z0-9_-]{12,}|Bearer\s+\S+)", re.IGNORECASE)


def configure_desktop_logging(log_root: Path) -> logging.Logger:
    log_root.mkdir(parents=True, exist_ok=True, mode=0o700)
    logger = logging.getLogger("northstar.desktop")
    if not any(isinstance(handler, RotatingFileHandler) for handler in logger.handlers):
        handler = RotatingFileHandler(
            log_root / "northstar.jsonl",
            maxBytes=2 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter("%(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False
    return logger


class DiagnosticExporter:
    def __init__(self, output_root: Path) -> None:
        self.output_root = output_root.resolve()
        self.output_root.mkdir(parents=True, exist_ok=True, mode=0o700)

    def export_safe(
        self,
        *,
        build: dict[str, str],
        schema_revision: str,
        provider_states: dict[str, str],
        task_counts: dict[str, int],
        known_secrets: tuple[str, ...] = (),
    ) -> Path:
        diagnostic_id = "diag-" + uuid4().hex
        payload = {
            "diagnostic_id": diagnostic_id,
            "created_at": datetime.now(UTC).isoformat(),
            "build": self._safe_mapping(build, str),
            "schema_revision": str(schema_revision)[:64],
            "provider_states": self._safe_mapping(provider_states, str),
            "task_counts": self._safe_mapping(task_counts, int),
        }
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, indent=2)
        forbidden = tuple(item for item in known_secrets if item)
        if _SECRET_PATTERN.search(raw) or any(secret in raw for secret in forbidden):
            raise ValueError("diagnostic redaction failed")
        destination = self.output_root / f"{diagnostic_id}.zip"
        with zipfile.ZipFile(destination, "x", compression=zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("diagnostic.json", raw)
        return destination

    @staticmethod
    def _safe_mapping(value: dict[str, object], value_type: type) -> dict[str, object]:
        result: dict[str, object] = {}
        for key, item in value.items():
            if _SENSITIVE_KEY.search(str(key)) or not isinstance(item, value_type):
                continue
            result[str(key)[:64]] = item if value_type is int else str(item)[:256]
        return result
