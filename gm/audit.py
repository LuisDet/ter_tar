"""Historial local de deploys (JSONL en logs/)."""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from .config import ROOT

AUDIT_PATH = ROOT / "logs" / "deploy_audit.jsonl"


@dataclass
class AuditEntry:
    env: str
    source: str
    ref: str
    success: bool
    schema: str = ""
    pr: int | None = None
    branch: str = ""
    error: str = ""
    log_file: str = ""
    dry_run: bool = False
    dml_only: bool = False
    ts: str = ""

    def __post_init__(self) -> None:
        if not self.ts:
            self.ts = datetime.now().isoformat(timespec="seconds")


def record_deploy(entry: AuditEntry, path: Path | None = None) -> Path:
    """Append una línea JSON. No lanza (deploy no debe fallar por audit)."""
    path = path or AUDIT_PATH
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(asdict(entry), ensure_ascii=False) + "\n")
        return path
    except OSError:
        return path


def recent_deploys(n: int = 20, path: Path | None = None) -> list[dict]:
    path = path or AUDIT_PATH
    if not path.is_file():
        return []
    lines = path.read_text(encoding="utf-8").splitlines()
    out: list[dict] = []
    for ln in lines[-n:]:
        ln = ln.strip()
        if not ln:
            continue
        try:
            out.append(json.loads(ln))
        except json.JSONDecodeError:
            continue
    return out


COMPANION_AUDIT_PATH = ROOT / "logs" / "companion_audit.jsonl"


@dataclass
class CompanionEntry:
    action: str
    ticket: str = ""
    success: bool = True
    detail: str = ""
    ts: str = ""

    def __post_init__(self) -> None:
        if not self.ts:
            self.ts = datetime.now().isoformat(timespec="seconds")


def record_companion(entry: CompanionEntry, path: Path | None = None) -> Path:
    """Append evento Companion (JSONL). No lanza."""
    path = path or COMPANION_AUDIT_PATH
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(asdict(entry), ensure_ascii=False) + "\n")
        return path
    except OSError:
        return path


OBJECT_TRACK_PATH = ROOT / "logs" / "object_track.jsonl"


@dataclass
class ObjectTrackEntry:
    ticket_user: str
    ticket_key: str
    branch: str
    stem: str
    path: str = ""
    event: str = ""  # touched | landed_developer | landed_integracion | landed_master | deployed
    env: str = ""
    sha: str = ""
    pr: int | None = None
    ts: str = ""

    def __post_init__(self) -> None:
        if not self.ts:
            self.ts = datetime.now().isoformat(timespec="seconds")


def record_object_track(entry: ObjectTrackEntry, path: Path | None = None) -> Path:
    path = path or OBJECT_TRACK_PATH
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(asdict(entry), ensure_ascii=False) + "\n")
        return path
    except OSError:
        return path


def read_object_track(path: Path | None = None) -> list[dict]:
    path = path or OBJECT_TRACK_PATH
    if not path.is_file():
        return []
    out: list[dict] = []
    for ln in path.read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            out.append(json.loads(ln))
        except json.JSONDecodeError:
            continue
    return out


def deploys_for_pr(pr: int, path: Path | None = None) -> list[dict]:
    """Todas las entradas de deploy_audit para un PR (cualquier env)."""
    path = path or AUDIT_PATH
    if not path.is_file():
        return []
    out: list[dict] = []
    for ln in path.read_text(encoding="utf-8").splitlines():
        ln = ln.strip()
        if not ln:
            continue
        try:
            row = json.loads(ln)
        except json.JSONDecodeError:
            continue
        if row.get("pr") == pr:
            out.append(row)
    return out
