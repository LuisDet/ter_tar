"""Despliegue: Oracle (una conexión) + orquestación."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from config import ROOT, Config, Oracle, resolve_oracle
from core import FILE_TYPE, PLSQL_EXT, DeployError, GitError, OracleConfigError, SqlFileError, say
from git import PrResolver, commit_diff, order_objects, pr_merge_commit, switch_branch, switch_detach, validate_pdc

_ora_ready = False
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_$#]*$")
_SKIP_ORA = {955, 1430}  # ORA-00955 objeto existente; ORA-01430 columna existente
_PLSQL_KIND = {"SP": "PROCEDURE", "SF": "FUNCTION", "SPS": "PACKAGE", "SPB": "PACKAGE BODY", "TRG": "TRIGGER"}
_PLSQL_OTYPE = {"SP": "PROCEDURE", "SF": "FUNCTION", "SPS": "PACKAGE", "SPB": "PACKAGE BODY", "TRG": "TRIGGER"}
_RECOMPILE_ORDER = {"PACKAGE": 0, "PACKAGE BODY": 1, "PROCEDURE": 2, "FUNCTION": 2, "TRIGGER": 3, "VIEW": 4}
_MAX_TERM_ERRS = 4
_MAX_RECOMPILE_PASSES = 3


def _compact_ora(text: str) -> str:
    """Primera línea del error Oracle, sin listas largas de 'when expecting'."""
    first = text.strip().splitlines()[0].strip() if text.strip() else ""
    m = re.match(r"((?:PLS|ORA)-\d+):\s*(.+)", first, re.I)
    if not m:
        return first[:90] + ("…" if len(first) > 90 else "")
    code, msg = m.group(1).upper(), m.group(2)
    msg = re.split(r"\s+when expecting\b", msg, maxsplit=1, flags=re.I)[0].strip()
    msg = re.sub(r"\s+The symbol\b.*", "", msg, flags=re.I).strip()
    if len(msg) > 72:
        msg = msg[:69] + "…"
    return f"{code}: {msg}"


class DeployLog:
    """Log en logs/{ambiente}_{ref}_{fecha}.log"""

    def __init__(self, path: Path):
        self.path = path
        self.lines: list[str] = []

    def add(self, level: str, msg: str) -> None:
        self.lines.append(f"[{level}] {msg}")

    def write(self) -> None:
        if not self.lines:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text("\n".join(self.lines) + "\n", encoding="utf-8")


def _log_path(env_name: str, req: DeployRequest, ref: str) -> Path:
    label = f"pr-{req.pr}" if req.source == "pr" and req.pr else ref[:12]
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    return ROOT / "logs" / f"{env_name}_{label}_{ts}.log"


def _ora_code(exc: BaseException) -> int | None:
    err = getattr(exc, "args", (None,))[0]
    return getattr(err, "code", None)


def _skip_exists(rel: str, stmt: str) -> str:
    m = re.search(
        r"CREATE\s+(?:OR\s+REPLACE\s+)?(?:TABLE|SEQUENCE|INDEX|SYNONYM|VIEW)\s+(\w+)",
        stmt, flags=re.I,
    )
    if m:
        return f"{rel}: {m.group(1)} ya existe en la base de datos; no se compiló."
    m = re.search(r"ALTER\s+TABLE\s+(\w+)\s+ADD\s*\(?\s*(\w+)", stmt, flags=re.I)
    if m:
        return f"{rel}: columna {m.group(2)} en {m.group(1)} ya existe; no se aplicó."
    return f"{rel}: objeto ya existe en la base de datos; no se compiló."


def _valid_schema(name: str) -> str:
    n = name.strip().upper()
    if not _IDENT.match(n):
        raise OracleConfigError(f"Esquema Oracle inválido: {name!r}")
    return n


def _adapt_pdc(stmts: list[str], deploy_user: str, owner: str) -> list[str]:
    """Sinónimos en el usuario de conexión; si conecta como dueño, solo GRANT sobre owner.obj."""
    owner = owner.upper()
    deploy_user = deploy_user.upper()
    obj_by_syn: dict[str, str] = {}
    out: list[str] = []
    owner_deploy = deploy_user == owner

    for s in stmts:
        m = re.match(
            r"CREATE\s+(?:OR\s+REPLACE\s+)?SYNONYM\s+(\w+)\s+FOR\s+(\w+)\.(\w+)",
            s, flags=re.I,
        )
        if m:
            syn, sch, obj = (g.upper() for g in m.groups())
            obj_by_syn[syn] = f"{sch}.{obj}"
            if owner_deploy and sch == owner and syn == obj:
                continue
            out.append(s)
            continue
        if owner_deploy and re.search(r"\bGRANT\b", s, re.I):
            gm = re.search(r"\bON\s+(\w+)\b", s, re.I)
            if gm:
                key = gm.group(1).upper()
                if key in obj_by_syn:
                    s = s[:gm.start(1)] + obj_by_syn[key] + s[gm.end(1):]
        out.append(s)
    return out


@dataclass
class DeployRequest:
    env_name: str
    source: Literal["pr", "commit"]
    pr: int | None = None
    commit: str | None = None
    dry_run: bool = False
    dml_only: bool = False


def _read_sql(repo: str, rel: str) -> str:
    p = Path(repo) / rel.replace("\\", "/")
    if not p.is_file():
        raise SqlFileError(f"No existe: {p}")
    return p.read_text(encoding="utf-8")


def _clean_sql(sql: str) -> str:
    sql = re.sub(r"(--.*?$)|(/\*.*?\*/)", "", sql, flags=re.M | re.S)
    return re.sub(r"\s+", " ", sql).strip().rstrip("/")


def _statements(rel: str, sql: str) -> list[str]:
    """PL/SQL por '/'; SQL/PDC por ';' (sinónimo antes que grant)."""
    ext = rel.rsplit(".", 1)[-1].upper()
    if ext in PLSQL_EXT:
        return [b.strip().rstrip("/") for b in re.split(r"\n\s*/\s*\n", sql) if b.strip()]
    stmts = [s.strip() for s in _clean_sql(sql).split(";") if s.strip()]
    if ext == "PDC":
        syn = [s for s in stmts if "SYNONYM" in s.upper()]
        return syn + [s for s in stmts if s not in syn]
    return stmts


class Runner:
    """Compilar → DML → recompilar inválidos del esquema → validar."""

    def __init__(self, ora: Oracle, repo: str, stop_on_error: bool, dry: bool, log: DeployLog | None = None):
        if not dry and not ora.ok():
            raise OracleConfigError("Oracle incompleto en config.json.")
        self.ora, self.repo, self.stop, self.dry = ora, repo, stop_on_error, dry
        self._log = log
        self._conn = self._cur = None
        self._deploy_user: str | None = None
        self._owner: str | None = None
        self._session_schema: str | None = None
        self._compile_errors: set[str] = set()
        self._terminal_shown: set[str] = set()

    def __enter__(self):
        if self.dry:
            return self
        global _ora_ready
        import oracledb
        if not _ora_ready:
            oracledb.init_oracle_client(); _ora_ready = True
        self._conn = oracledb.connect(user=self.ora.user, password=self.ora.password, dsn=self.ora.dsn)
        self._cur = self._conn.cursor()
        self._deploy_user = _valid_schema(self.ora.user)
        self._owner = _valid_schema(self.ora.owner())
        return self

    def __exit__(self, exc_type, *_):
        if self.dry or not self._conn:
            return
        if exc_type:
            self._conn.rollback(); say("WARN", "Rollback.")
        else:
            self._conn.commit(); say("OK", "Commit Oracle.")
        self._conn.close()

    def _note(self, level: str, msg: str) -> None:
        say(level, msg)
        if self._log:
            self._log.add(level, msg)

    def _fail(self, msg: str):
        self._note("ERR", msg)
        if self.stop:
            raise RuntimeError(msg)

    def _object_status(self, name: str, object_type: str) -> str | None:
        self._cur.execute(
            "SELECT status FROM all_objects WHERE owner=:o AND object_name=:n AND object_type=:t",
            {"o": self._owner, "n": name, "t": object_type},
        )
        row = self._cur.fetchone()
        return row[0] if row else None

    def _fetch_invalid_objects(self) -> list[tuple[str, str]]:
        self._cur.execute(
            "SELECT object_name, object_type FROM all_objects "
            "WHERE owner=:o AND status='INVALID' "
            "AND object_type IN ('PROCEDURE','FUNCTION','PACKAGE','PACKAGE BODY','TRIGGER','VIEW') "
            "ORDER BY object_name, object_type",
            {"o": self._owner},
        )
        rows = self._cur.fetchall()
        return sorted(rows, key=lambda r: (_RECOMPILE_ORDER.get(r[1], 9), r[0]))

    def _alter_compile(self, name: str, object_type: str) -> None:
        if object_type == "PACKAGE BODY":
            self._cur.execute(f"ALTER PACKAGE {name} COMPILE BODY")
        elif object_type == "PACKAGE":
            self._cur.execute(f"ALTER PACKAGE {name} COMPILE")
        elif object_type in ("PROCEDURE", "FUNCTION", "VIEW"):
            self._cur.execute(f"ALTER {object_type} {name} COMPILE")
        elif object_type == "TRIGGER":
            self._cur.execute(f"ALTER TRIGGER {name} COMPILE")

    def _is_invalid(self, name: str, ext: str) -> bool:
        otype = _PLSQL_OTYPE.get(ext)
        return otype and self._object_status(name, otype) == "INVALID"

    def _fetch_errors(self, name: str) -> list[tuple]:
        self._cur.execute(
            "SELECT line, position, text, type FROM all_errors "
            "WHERE owner=:o AND name=:n ORDER BY line, position",
            {"o": self._owner, "n": name},
        )
        return self._cur.fetchall()

    def _report_plsql_errors(self, rel: str, name: str, ext: str, phase: str) -> bool:
        otype = _PLSQL_OTYPE.get(ext, ext)
        if self._object_status(name, otype) != "INVALID":
            return False
        errs = self._fetch_errors(name)
        kind = _PLSQL_KIND.get(ext, ext)
        short = rel.rsplit("/", 1)[-1] if rel else name

        if self._log:
            self._log.add("ERR", f"{rel or name} | {name} ({kind}) [{phase}]")
            if errs:
                for ln, pos, tx, typ in errs:
                    for line in tx.strip().splitlines():
                        self._log.add("ERR", f"  L{ln}:{pos} {typ or kind} | {line.strip()}")
            else:
                self._log.add("ERR", f"  {name} ({otype}) INVALID sin detalle en all_errors")

        if phase == "compile" and name not in self._terminal_shown:
            self._terminal_shown.add(name)
            self._note("ERR", f"  ✗ {short} → {name} ({kind})")
            if not errs:
                say("ERR", f"      estado INVALID (sin líneas en all_errors)")
            else:
                unique: list[tuple[int, int, str]] = []
                seen: set[tuple[int, int]] = set()
                for ln, pos, tx, _ in errs:
                    if (ln, pos) in seen:
                        continue
                    seen.add((ln, pos))
                    unique.append((ln, pos, tx))
                for i, (ln, pos, tx) in enumerate(unique):
                    if i >= _MAX_TERM_ERRS:
                        self._note("ERR", f"      … +{len(unique) - _MAX_TERM_ERRS} error(es) más (ver log)")
                        break
                    say("ERR", f"      L{ln}:{pos}  {_compact_ora(tx)}")

        self._compile_errors.add(name)
        return True

    def _report_invalid_object(self, name: str, otype: str, phase: str) -> None:
        if self._object_status(name, otype) != "INVALID":
            return
        errs = self._fetch_errors(name)
        if self._log:
            self._log.add("ERR", f"{name} ({otype}) [{phase}]")
            for ln, pos, tx, typ in errs:
                for line in tx.strip().splitlines():
                    self._log.add("ERR", f"  L{ln}:{pos} {typ or otype} | {line.strip()}")
            if not errs:
                self._log.add("ERR", f"  INVALID sin detalle en all_errors")
        if name not in self._terminal_shown:
            self._terminal_shown.add(name)
            self._note("ERR", f"  ✗ {name} ({otype})")
            if errs:
                ln, pos, tx, _ = errs[0]
                say("ERR", f"      L{ln}:{pos}  {_compact_ora(tx)}")
            else:
                say("ERR", "      INVALID — recompilación no resolvió el estado")
        self._compile_errors.add(name)

    def run(self, paths: list[str], dml: list[str], dml_only: bool = False) -> None:
        if not dml_only:
            self._compile(paths)
        for p in dml:
            self._run_dml(p)
        if not dml_only:
            self._recompile_schema_invalid()
            if self._compile_errors:
                objs = ", ".join(sorted(self._compile_errors))
                self._fail(f"Compilación fallida — {len(self._compile_errors)} objeto(s): {objs}")

    def _set_schema(self, schema: str | None) -> None:
        if self.dry or not schema or schema == self._session_schema:
            return
        self._cur.execute(f"ALTER SESSION SET CURRENT_SCHEMA = {schema}")
        self._session_schema = schema

    def _execute(self, rel: str, stmt: str) -> None:
        try:
            self._cur.execute(stmt)
        except Exception as e:
            if _ora_code(e) in _SKIP_ORA:
                msg = f"  {_skip_exists(rel, stmt)}"
                self._note("WARN", msg)
                return
            raise

    def _compile(self, paths: list[str]) -> None:
        for rel in paths:
            try:
                if self.dry:
                    say("INFO", f"  [dry] {rel}"); continue
                ext = rel.rsplit(".", 1)[-1].upper()
                raw = _statements(rel, _read_sql(self.repo, rel))
                if ext == "PDC":
                    self._set_schema(self._deploy_user)
                    stmts = _adapt_pdc(raw, self._deploy_user, self._owner)
                else:
                    self._set_schema(self._owner if self._owner != self._deploy_user else self._deploy_user)
                    stmts = raw
                for stmt in stmts:
                    self._execute(rel, stmt)
                if ext in PLSQL_EXT:
                    name = rel.split("/")[-1].rsplit(".", 1)[0].upper()
                    if self._is_invalid(name, ext):
                        self._report_plsql_errors(rel, name, ext, "compile")
            except (SqlFileError, Exception) as e:
                self._fail(f"{rel}: {e}")

    def _recompile_schema_invalid(self) -> None:
        """Al final: busca INVALID en el esquema y recompila (varias pasadas por dependencias)."""
        if self.dry:
            say("INFO", "  [dry] recompilar inválidos del esquema"); return

        self._set_schema(self._owner if self._owner != self._deploy_user else self._deploy_user)
        self._compile_errors.clear()

        for pass_num in range(1, _MAX_RECOMPILE_PASSES + 1):
            invalid = self._fetch_invalid_objects()
            if not invalid:
                if pass_num == 1:
                    say("INFO", f"  Esquema {self._owner}: sin objetos inválidos.")
                return

            if pass_num == 1:
                names = sorted({n for n, _ in invalid})
                self._note("INFO", f"  Recompilando {len(invalid)} inválido(s) en {self._owner}: {', '.join(names)}")

            for name, otype in invalid:
                try:
                    self._alter_compile(name, otype)
                except Exception as e:
                    if self._log:
                        self._log.add("WARN", f"ALTER {otype} {name}: {e}")

            if not self._fetch_invalid_objects():
                self._note("OK", f"  Esquema {self._owner}: objetos recompilados correctamente.")
                return

        for name, otype in self._fetch_invalid_objects():
            self._report_invalid_object(name, otype, "final")

    def _run_dml(self, path: str) -> None:
        try:
            if self.dry:
                say("INFO", f"  [dry] DML {path}"); return
            self._set_schema(self._owner if self._owner != self._deploy_user else self._deploy_user)
            for stmt in _statements(path, _read_sql(self.repo, path)):
                self._cur.execute(stmt)
        except Exception as e:
            self._fail(f"DML {path}: {e}")


def _diff(cfg: Config, env, req: DeployRequest) -> tuple[list[str], str]:
    repo = cfg.repo_path
    if req.source == "pr":
        assert req.pr
        try:
            return PrResolver(repo, cfg.pr_provider, cfg.pr_remote).diff(req.pr, env.base_branch or env.branch)
        except GitError:
            sha = pr_merge_commit(repo, str(req.pr))
            if not sha:
                raise DeployError(f"PR #{req.pr} no resuelto.")
            return commit_diff(repo, sha), sha
    return commit_diff(repo, req.commit or ""), req.commit or ""


def run_deploy(cfg: Config, req: DeployRequest) -> int:
    env = cfg.env(req.env_name)
    if not env.branch:
        raise DeployError(f"Sin rama en ambiente '{req.env_name}'.")
    if not env.oracle.dsn.strip():
        raise OracleConfigError(f"Configure DSN: config env oracle {req.env_name} --dsn ...")

    dry = req.dry_run or cfg.dry_run
    ora = env.oracle if dry else resolve_oracle(env.oracle, req.env_name)
    log: DeployLog | None = None
    say("INFO", f"{req.env_name} -> {env.branch} | repo: {cfg.repo_path}")
    switch_branch(cfg.repo_path, env.branch, cfg.fetch_on_checkout)
    try:
        lines, ref = _diff(cfg, env, req)
        if not lines:
            say("WARN", "Sin archivos A/M."); return 0
        compile_q, dml_q = order_objects(lines)
        if not compile_q and not dml_q:
            say("WARN", "Nada procesable."); return 0
        if req.dml_only and not dml_q:
            say("WARN", "Sin DML en el diff."); return 0

        # Validar que todo objeto nuevo tenga su sinónimo (.pdc)
        missing_pdc = validate_pdc(compile_q, cfg.repo_path)
        if missing_pdc:
            say("ERR", "Objetos sin sinonimo (.pdc):")
            for m in missing_pdc:
                say("ERR", f"  - {m}")
            if not dry:
                raise DeployError(f"{len(missing_pdc)} objeto(s) sin .pdc. Agregue el sinonimo antes de desplegar.")
            say("WARN", "Continuando dry-run sin .pdc...")

        if not dry:
            log = DeployLog(_log_path(req.env_name, req, ref))
            src = f"PR #{req.pr}" if req.source == "pr" and req.pr else f"Commit {ref}"
            log.add("INFO", f"Ambiente: {req.env_name}")
            log.add("INFO", f"Rama: {env.branch}")
            log.add("INFO", f"Fuente: {src}")
            log.add("INFO", f"Repositorio: {cfg.repo_path}")
            log.add("INFO", f"Esquema: {ora.owner()}")
            log.add("INFO", f"Inicio: {datetime.now().isoformat(timespec='seconds')}")
            log.add("INFO", "")
        mode = " | solo DML" if req.dml_only else ""
        say("INFO", f"Ref {ref} | compile {len(compile_q)} | DML {len(dml_q)}{mode}")
        switch_detach(cfg.repo_path, ref)
        with Runner(ora, cfg.repo_path, cfg.stop_on_error, dry, log) as r:
            r.run(compile_q, dml_q, req.dml_only)
        if log:
            log.add("INFO", f"Fin: {datetime.now().isoformat(timespec='seconds')} — OK")
        return 0
    except Exception:
        if log:
            log.add("ERR", f"Fin: {datetime.now().isoformat(timespec='seconds')} — FALLÓ")
        raise
    finally:
        if log:
            log.write()
            say("INFO", f"Log: {log.path}")
        say("INFO", f"Restaurando {env.branch}...")
        switch_branch(cfg.repo_path, env.branch, False)
