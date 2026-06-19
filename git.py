"""Git, PRs y orden de despliegue según estructura de carpetas."""

from __future__ import annotations

import json
import subprocess

from core import (PATH_ALTER, PATH_DML, PATH_INDEX, PATH_PDC, PATH_SEQ, PATH_TABLE,
                  DeployError, GitError, PLSQL_EXT)

_BB = ("refs/pull-requests/{n}/from:pr-{n}-head", "pull-requests/{n}/from:pr-{n}-head")


def _git(repo: str, *args: str, check: bool = True) -> str:
    r = subprocess.run(["git", "-C", repo, *args], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if check and r.returncode:
        raise GitError(r.stderr.strip() or r.stdout.strip())
    return r.stdout.strip()


def _git_ok(repo: str, *args: str) -> bool:
    return subprocess.run(["git", "-C", repo, *args], capture_output=True).returncode == 0


def switch_branch(repo: str, branch: str, fetch: bool = True) -> None:
    if fetch:
        _git(repo, "fetch", "origin", branch, check=False)
    if _git(repo, "branch", "--list", branch, check=False):
        _git(repo, "switch", branch)
    elif _git(repo, "branch", "-r", "--list", f"origin/{branch}", check=False):
        _git(repo, "switch", "-C", branch, f"origin/{branch}")
    else:
        raise GitError(f"Rama '{branch}' no encontrada.")


def switch_detach(repo: str, ref: str) -> None:
    _git(repo, "switch", "--detach", ref)


def commit_diff(repo: str, sha: str) -> list[str]:
    if _git_ok(repo, "rev-parse", f"{sha}^"):
        out = _git(repo, "diff", "--name-status", f"{sha}^", sha)
    else:
        out = _git(repo, "diff-tree", "--root", "--no-commit-id", "--name-status", "-r", sha)
    return [ln for ln in out.splitlines() if ln.strip()]


def pr_merge_commit(repo: str, n: str) -> str:
    out = _git(repo, "log", "--oneline", f"--grep=#{n})", check=False)
    lines = [ln for ln in out.splitlines() if ln.strip()]
    return lines[0].split()[0] if lines else ""


class PrResolver:
    def __init__(self, repo: str, provider: str = "auto", remote: str = "origin"):
        self.repo, self.provider, self.remote = repo, provider, remote

    def diff(self, n: int, base_branch: str) -> tuple[list[str], str]:
        head, base = self._refs(n, base_branch)
        mb = _git(self.repo, "merge-base", base, head)
        return [ln for ln in _git(self.repo, "diff", "--name-status", f"{mb}..{head}").splitlines() if ln.strip()], head

    def _refs(self, n: int, base_branch: str) -> tuple[str, str]:
        if self.provider == "github":
            return self._github(n, base_branch)
        if self.provider == "bitbucket":
            return self._bitbucket(n, base_branch)
        try:
            return self._bitbucket(n, base_branch)
        except GitError:
            return self._github(n, base_branch)

    def _bitbucket(self, n: int, base: str) -> tuple[str, str]:
        head = f"pr-{n}-head"
        if not self._ref(head):
            for pat in _BB:
                subprocess.run(["git", "-C", self.repo, "fetch", self.remote, pat.format(n=n)], capture_output=True)
                if self._ref(head):
                    break
        if not self._ref(head):
            raise GitError(f"PR #{n} no encontrado en Bitbucket.")
        return head, self._base(n, base)

    def _github(self, n: int, base: str) -> tuple[str, str]:
        head = f"pr-{n}-head"
        subprocess.run(["git", "-C", self.repo, "fetch", self.remote, f"pull/{n}/head:{head}"], capture_output=True)
        if not self._ref(head):
            raise GitError(f"PR #{n} no encontrado en GitHub.")
        return head, self._base(n, bb := self._gh_base(n) or base)

    def _base(self, n: int, branch: str) -> str:
        for ref in (f"pr-{n}-base", f"{self.remote}/{branch}", branch):
            if self._ref(ref):
                return ref
        subprocess.run(["git", "-C", self.repo, "fetch", self.remote, branch], capture_output=True)
        return f"{self.remote}/{branch}" if self._ref(f"{self.remote}/{branch}") else branch

    def _ref(self, ref: str) -> bool:
        return subprocess.run(["git", "-C", self.repo, "rev-parse", "--verify", ref], capture_output=True).returncode == 0

    def _gh_base(self, n: int) -> str | None:
        try:
            r = subprocess.run(["gh", "pr", "view", str(n), "--json", "baseRefName"], cwd=self.repo, capture_output=True, text=True)
            return json.loads(r.stdout).get("baseRefName") if r.returncode == 0 else None
        except FileNotFoundError:
            return None


def _classify(path: str) -> str:
    """
    Rutas:
      mrd/table/{tabla}/CREATE.sql  → create
      mrd/table/{tabla}/alter/      → alter
      mrd/table/{tabla}/dml/        → dml
      mrd/{tabla}/{tabla}.sql       → create (legacy)
      mrd/seq/, mrd/index/, mrd/sp|sf|spp, mrd/pdc/
    """
    p = path.replace("\\", "/")
    up, parts = p.upper(), p.split("/")
    fname = parts[-1]
    if "." not in fname:
        return "skip"
    stem, ext = fname.rsplit(".", 1)
    ext, stem_u = ext.upper(), stem.upper()

    if PATH_TABLE in up:
        if PATH_DML in up and ext == "SQL":
            return "dml"
        if PATH_ALTER in up and ext == "SQL":
            return "alter"
        if stem_u == "CREATE" and ext == "SQL":
            return "create"

    if PATH_DML in up:
        return "dml"
    if PATH_ALTER in up and ext == "SQL":
        return "alter"
    if PATH_SEQ in up and ext == "SQL":
        return "seq"
    if PATH_INDEX in up and ext == "SQL":
        return "index"
    if ext == "SQL" and len(parts) >= 2 and parts[-2].upper() == stem_u:
        return "create"
    if ext in PLSQL_EXT:
        return ext.lower()
    if ext == "PDC" and PATH_PDC in up:
        return "pdc"
    if ext == "SQL":
        return "sql"
    raise DeployError(f"Ruta no reconocida: {path}")


def _stem(path: str) -> str:
    """Nombre de archivo sin extensión (para .pdc, .sp, etc.)."""
    return path.split("/")[-1].rsplit(".", 1)[0].upper()


def _pair_stem(path: str, kind: str) -> str:
    """Stem para emparejar .pdc: en table/{tabla}/CREATE.sql usa {tabla}."""
    parts = path.replace("\\", "/").split("/")
    up = [x.upper() for x in parts]
    if "TABLE" in up and kind in ("create", "alter"):
        i = up.index("TABLE")
        if i + 1 < len(parts) - 1:
            return parts[i + 1].upper()
    return _stem(path)


def _pair_pdc(queue: list[str], stem: str, by_stem: dict, used: set[str]) -> None:
    """Agrega .pdc emparejado (mismo nombre) si existe y no se usó."""
    pdc = by_stem.get(stem, {}).get("PDC")
    if pdc and pdc not in used:
        queue.append(pdc)
        used.add(pdc)


def order_objects(lines: list[str]) -> tuple[list[str], list[str]]:
    """Orden: CREATE+.pdc → ALTER → SEQ+.pdc → INDEX+.pdc → PL/SQL+.pdc → TRG+.pdc → DML."""
    creates, alters, seqs, indexes, misc_sql, dml = [], [], [], [], [], []
    by_stem: dict[str, dict[str, str]] = {}  # stem → {ext: path}

    for ln in lines:
        parts = ln.split("\t")
        if len(parts) < 2 or parts[0][0].upper() == "D":
            continue
        path = parts[-1]
        kind = _classify(path)
        if kind == "skip":
            continue
        if kind == "dml":
            dml.append(path)
        elif kind == "create":
            creates.append(path)
        elif kind == "alter":
            alters.append(path)
        elif kind == "seq":
            seqs.append(path)
        elif kind == "index":
            indexes.append(path)
        elif kind == "sql":
            misc_sql.append(path)
        elif kind in ("sp", "sf", "sps", "spb", "trg", "pdc"):
            by_stem.setdefault(_stem(path), {})[kind.upper()] = path

    queue: list[str] = []
    used_pdc: set[str] = set()

    # DDL: cada create/seq/index seguido de su sinónimo (.pdc)
    for path in sorted(creates):
        queue.append(path)
        _pair_pdc(queue, _pair_stem(path, "create"), by_stem, used_pdc)
    for path in sorted(alters):
        queue.append(path)
    for path in sorted(seqs):
        queue.append(path)
        _pair_pdc(queue, _stem(path), by_stem, used_pdc)
    for path in sorted(indexes):
        queue.append(path)
        _pair_pdc(queue, _stem(path), by_stem, used_pdc)
    queue.extend(sorted(misc_sql))

    # PL/SQL: objeto → .pdc (sinónimo antes que PL/SQL que lo usa)
    for stem in sorted(by_stem):
        f = by_stem[stem]
        if "SPS" in f:
            queue.append(f["SPS"])
            if "SPB" in f:
                queue.append(f["SPB"])
            if "PDC" in f and f["PDC"] not in used_pdc:
                queue.append(f["PDC"]); used_pdc.add(f["PDC"])
        elif "SP" in f:
            queue.append(f["SP"])
            if "PDC" in f and f["PDC"] not in used_pdc:
                queue.append(f["PDC"]); used_pdc.add(f["PDC"])
        elif "SF" in f:
            queue.append(f["SF"])
            if "PDC" in f and f["PDC"] not in used_pdc:
                queue.append(f["PDC"]); used_pdc.add(f["PDC"])
        elif "TRG" in f:
            queue.append(f["TRG"])
            if "PDC" in f and f["PDC"] not in used_pdc:
                queue.append(f["PDC"]); used_pdc.add(f["PDC"])
        elif "PDC" in f and f["PDC"] not in used_pdc:
            queue.append(f["PDC"])

    return queue, sorted(dml)


# --- Validación de sinónimos (PDC) ---

_PLCOMP_PATHS = ("/SP/", "/SF/", "/SPP/", "/TRG/")
_NEEDS_PDC_EXT = {"SP", "SF", "SPS", "SPB", "TRG"}


def validate_pdc(queue: list[str], repo: str) -> list[str]:
    """Retorna lista de objetos que NO tienen su .pdc correspondiente.

    Verifica:
      - PL/SQL (sp/, sf/, spp/, trg/) → pdc/{stem}.pdc
      - CREATE TABLE → pdc/{tabla}.pdc
      - SEQUENCES → pdc/{stem}.pdc
    Busca primero en la cola de despliegue y luego en disco.
    """
    from pathlib import Path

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
                if tabla not in pdc_in_queue:
                    pdc_path = Path(repo) / "mrd" / "pdc" / f"{tabla.lower()}.pdc"
                    if not pdc_path.exists():
                        missing.append(f"TABLA {tabla} - falta pdc/{tabla.lower()}.pdc")

        # Secuencias: seq/{name}.sql → pdc/{name}.pdc
        elif kind == "seq":
            stem = _stem(p)
            if stem not in pdc_in_queue:
                pdc_path = Path(repo) / "mrd" / "pdc" / f"{stem.lower()}.pdc"
                if not pdc_path.exists():
                    missing.append(f"SECUENCIA {stem} - falta pdc/{stem.lower()}.pdc")

        # PL/SQL: sp/, sf/, spp/, trg/ → pdc/{stem}.pdc
        elif kind in ("sp", "sf", "sps", "spb", "trg"):
            stem = _stem(p)
            if stem not in pdc_in_queue:
                pdc_path = Path(repo) / "mrd" / "pdc" / f"{stem.lower()}.pdc"
                if not pdc_path.exists():
                    tipo = {"sp": "PROCEDURE", "sf": "FUNCTION", "sps": "PACKAGE",
                            "spb": "PACKAGE BODY", "trg": "TRIGGER"}.get(kind, kind)
                    missing.append(f"{tipo} {stem} - falta pdc/{stem.lower()}.pdc")

    return missing
