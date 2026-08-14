"""Validaciones de objetos de despliegue."""

from __future__ import annotations

import re
from collections.abc import Callable
from pathlib import Path

from .git import _classify, _stem

_RE_SYN = re.compile(
    r"CREATE\s+(?:OR\s+REPLACE\s+)?SYNONYM\s+(\w+)\s+FOR\s+(\w+)\.(\w+)",
    re.I,
)
_RE_GRANT_ON = re.compile(r"\bGRANT\b.+\bON\s+(\w+)\b", re.I)
_RE_COMMENT = re.compile(r"(--.*?$)|(/\*.*?\*/)", re.M | re.S)


def validate_pdc(queue: list[str], repo: str, added_stems: set[str] | None = None) -> list[str]:
    """Retorna lista de objetos que NO tienen su .pdc correspondiente.

    Verifica:
      - PL/SQL (sp/, sf/, spp/, trg/) → pdc/{stem}.pdc
      - CREATE TABLE → pdc/{tabla}.pdc
      - SEQUENCES → pdc/{stem}.pdc
    Busca primero en la cola de despliegue y luego en disco.

    Si `added_stems` se provee, solo se exige .pdc para los stems agregados
    (status A en el diff); las modificaciones (M) no se validan.
    """
    pdc_in_queue: set[str] = set()
    missing: list[str] = []

    for p in queue:
        kind = _classify(p)
        if kind == "pdc":
            pdc_in_queue.add(_stem(p))

    for p in queue:
        kind = _classify(p)
        up = p.replace("\\", "/").upper()

        # Tablas: table/{tabla}/CREATE.sql → pdc/{tabla}.pdc
        if kind == "create" and "/TABLE/" in up:
            parts = p.replace("\\", "/").split("/")
            idx = next((i for i, x in enumerate(parts) if x.upper() == "TABLE"), None)
            if idx is not None and idx + 1 < len(parts):
                tabla = parts[idx + 1].upper()
                if added_stems is not None and tabla not in added_stems:
                    continue
                if tabla not in pdc_in_queue:
                    pdc_path = Path(repo) / "mrd" / "pdc" / f"{tabla.lower()}.pdc"
                    if not pdc_path.exists():
                        missing.append(f"TABLA {tabla} - falta pdc/{tabla.lower()}.pdc")

        # Secuencias: seq/{name}.sql → pdc/{name}.pdc
        elif kind == "seq":
            stem = _stem(p)
            if added_stems is not None and stem not in added_stems:
                continue
            if stem not in pdc_in_queue:
                pdc_path = Path(repo) / "mrd" / "pdc" / f"{stem.lower()}.pdc"
                if not pdc_path.exists():
                    missing.append(f"SECUENCIA {stem} - falta pdc/{stem.lower()}.pdc")

        # PL/SQL: sp/, sf/, spp/, trg/ → pdc/{stem}.pdc
        elif kind in ("sp", "sf", "sps", "spb", "trg"):
            stem = _stem(p)
            if added_stems is not None and stem not in added_stems:
                continue
            if stem not in pdc_in_queue:
                pdc_path = Path(repo) / "mrd" / "pdc" / f"{stem.lower()}.pdc"
                if not pdc_path.exists():
                    tipo = {"sp": "PROCEDURE", "sf": "FUNCTION", "sps": "PACKAGE",
                            "spb": "PACKAGE BODY", "trg": "TRIGGER"}.get(kind, kind)
                    missing.append(f"{tipo} {stem} - falta pdc/{stem.lower()}.pdc")

    return missing


def object_stem_from_path(path: str) -> str | None:
    """Nombre de objeto Oracle que un path de cola crea/modifica (si aplica)."""
    kind = _classify(path)
    up = path.replace("\\", "/").upper()
    if kind == "create" and "/TABLE/" in up:
        parts = path.replace("\\", "/").split("/")
        idx = next((i for i, x in enumerate(parts) if x.upper() == "TABLE"), None)
        if idx is not None and idx + 1 < len(parts):
            return parts[idx + 1].upper()
    if kind in ("seq", "index", "sp", "sf", "sps", "spb", "trg", "pdc"):
        return _stem(path)
    if kind == "create":
        return _stem(path)
    return None


def rewrite_for_schema(text: str, src_schema: str, dst_schema: str) -> str:
    """Reescribe FOR SRC.obj → FOR DST.obj (para sandbox)."""
    src, dst = src_schema.strip().upper(), dst_schema.strip().upper()
    if not src or not dst or src == dst:
        return text
    return re.sub(rf"(\bFOR\s+){re.escape(src)}(\.)", rf"\1{dst}\2", text, flags=re.I)


def _pdc_statements(text: str) -> list[str]:
    clean = _RE_COMMENT.sub("", text)
    clean = re.sub(r"\s+", " ", clean).strip().rstrip("/")
    return [s.strip() for s in clean.split(";") if s.strip()]


def parse_pdc(text: str) -> tuple[list[tuple[str, str, str]], list[str]]:
    """Retorna (synonyms: [(syn, schema, obj)], grant_targets: [name])."""
    syns: list[tuple[str, str, str]] = []
    grants: list[str] = []
    for stmt in _pdc_statements(text):
        m = _RE_SYN.search(stmt)
        if m:
            syns.append((m.group(1).upper(), m.group(2).upper(), m.group(3).upper()))
            continue
        g = _RE_GRANT_ON.search(stmt)
        if g:
            grants.append(g.group(1).upper())
    return syns, grants


def preflight_pdc(
    queue: list[str],
    repo: str,
    expected_schema: str,
    object_exists: Callable[[str, str], bool] | None = None,
    rewrite_schema: tuple[str, str] | None = None,
) -> list[str]:
    """Valida .pdc antes de ejecutar: destino del synonym y targets de GRANT.

    - FOR schema.obj: schema debe coincidir con expected_schema
    - obj debe estar en la cola *antes* de este .pdc, o existir en BD (si object_exists)
    - GRANT ON x: x debe ser un synonym definido en el mismo .pdc (o el obj referenciado)
    - rewrite_schema=(REAL, SBX): reescribe FOR REAL. → FOR SBX. antes de validar
    """
    errors: list[str] = []
    schema = (expected_schema or "").strip().upper()
    if not schema:
        return ["preflight PDC: schema esperado vacío"]

    available: set[str] = set()

    for path in queue:
        kind = _classify(path)
        if kind != "pdc":
            stem = object_stem_from_path(path)
            if stem:
                available.add(stem)
            continue

        rel = path.replace("\\", "/")
        pdc_file = Path(repo) / rel
        if not pdc_file.is_file():
            errors.append(f"{rel}: archivo .pdc no encontrado en disco")
            continue

        raw = pdc_file.read_text(encoding="utf-8", errors="replace")
        if rewrite_schema:
            raw = rewrite_for_schema(raw, rewrite_schema[0], rewrite_schema[1])
        syns, grants = parse_pdc(raw)
        if not syns and not grants:
            errors.append(f"{rel}: sin CREATE SYNONYM ni GRANT reconocibles")
            continue

        syn_names = {s for s, _, _ in syns}
        target_objs = {o for _, _, o in syns}

        for syn, sch, obj in syns:
            if sch != schema:
                errors.append(
                    f"{rel}: synonym {syn} FOR {sch}.{obj} — schema esperado {schema}"
                )
            in_queue = obj in available
            in_db = bool(object_exists and object_exists(sch, obj))
            if not in_queue and not in_db:
                where = "cola previa ni BD" if object_exists else "cola previa del deploy"
                errors.append(
                    f"{rel}: synonym {syn} FOR {sch}.{obj} — objeto no está en {where}"
                )

        for tgt in grants:
            if tgt in syn_names or tgt in target_objs or tgt in available:
                continue
            in_db = bool(object_exists and object_exists(schema, tgt))
            if in_db:
                continue
            errors.append(
                f"{rel}: GRANT ON {tgt} — no hay synonym/objeto {tgt} en este .pdc "
                f"ni en la cola previa"
            )

    return errors


# Identificadores con "traza" (p_traza, n_p_traza, tere_n_p_traza, n-p-traza, …)
_TRAZA_IDENT = re.compile(
    r"(?<![A-Za-z0-9_$#])[A-Za-z0-9_$#-]*traza[A-Za-z0-9_$#-]*(?![A-Za-z0-9_$#])",
    re.I,
)
_PLSQL_KINDS = frozenset({"sp", "sf", "sps", "spb", "trg"})


def find_active_traza(source: str) -> list[tuple[int, str]]:
    """Detecta identificadores *traza* en código activo (ignora --, /* */ y strings)."""
    hits: list[tuple[int, str]] = []
    in_block = False
    for lineno, line in enumerate(source.splitlines(), 1):
        code: list[str] = []
        j = 0
        in_str = False
        n = len(line)
        while j < n:
            if in_block:
                if j + 1 < n and line[j:j + 2] == "*/":
                    in_block = False
                    j += 2
                else:
                    j += 1
                continue
            if in_str:
                if line[j] == "'":
                    if j + 1 < n and line[j + 1] == "'":
                        j += 2
                        continue
                    in_str = False
                j += 1
                continue
            if j + 1 < n and line[j:j + 2] == "/*":
                in_block = True
                j += 2
                continue
            if j + 1 < n and line[j:j + 2] == "--":
                break
            if line[j] == "'":
                in_str = True
                j += 1
                continue
            code.append(line[j])
            j += 1
        text = "".join(code)
        for m in _TRAZA_IDENT.finditer(text):
            hits.append((lineno, m.group(0)))
    return hits


def preflight_traza(queue: list[str], repo: str) -> list[str]:
    """Errores por trazas activas en SP/SF/SPS/SPB/TRG del lote."""
    errors: list[str] = []
    for path in queue:
        kind = _classify(path)
        if kind not in _PLSQL_KINDS:
            continue
        rel = path.replace("\\", "/")
        fp = Path(repo) / rel
        if not fp.is_file():
            continue
        hits = find_active_traza(fp.read_text(encoding="utf-8", errors="replace"))
        if not hits:
            continue
        # agrupa por línea; muestra hasta 5
        shown = hits[:5]
        detail = "; ".join(f"L{ln}:{name}" for ln, name in shown)
        extra = f" (+{len(hits) - 5} más)" if len(hits) > 5 else ""
        errors.append(f"{rel}: traza(s) activa(s) — {detail}{extra}")
    return errors
