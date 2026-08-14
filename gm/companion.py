"""Git Companion: ramas {user}/{ticket}, sandbox -dev, rebase a Master, track y cleanup.

Flujo:
  Master = verdad prod
  {user}/{ticket}     = feature limpia (PR → Master)
  {user}/{ticket}-dev = sandbox opcional (solo si hay conflicto vs Developer)
"""

from __future__ import annotations

import argparse
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .audit import (
    CompanionEntry,
    ObjectTrackEntry,
    deploys_for_pr,
    read_object_track,
    record_companion,
    record_object_track,
)
from .config import Config, WorkflowConfig
from .core import DeployError, GitError, confirm, say
from .git import _classify, _git, _git_ok, _stem, commit_author

_DEFAULT_VERSION_RE = re.compile(
    r"(?i)(?:--\s*)?(?:version|versi[oó]n|ver)\s*[=:]\s*v?(\d+(?:\.\d+)*)",
)


def ticket_key(raw: str) -> str:
    """Clave que escribe el dev (ej. PROJ-123). Sin forzar prefijo T."""
    t = (raw or "").strip().replace(" ", "")
    if not t:
        raise DeployError("Ticket vacío.")
    t = t.replace("\\", "/")
    if "/" in t:
        t = t.split("/")[-1]
    if t.lower().endswith("-dev"):
        t = t[: -len("-dev")]
    return t


# compat tests / callers antiguos
def ticket_slug(ticket: str) -> str:
    return ticket_key(ticket)


def _ticket_user(wf: WorkflowConfig) -> str:
    u = (wf.ticket_user or "").strip()
    if not u:
        raise DeployError("Configure workflow.ticket_user en Config (pestaña Config / config.json).")
    if "/" in u or "\\" in u:
        raise DeployError("ticket_user no debe contener '/'.")
    return u


def feature_branch(wf: WorkflowConfig, ticket: str) -> str:
    return f"{_ticket_user(wf)}/{ticket_key(ticket)}"


def dev_branch(wf: WorkflowConfig, ticket: str) -> str:
    return f"{feature_branch(wf, ticket)}-dev"


# aliases legacy (tests / docs viejos)
def promote_name(wf: WorkflowConfig, ticket: str) -> str:
    return feature_branch(wf, ticket)


def integrate_name(wf: WorkflowConfig, ticket: str) -> str:
    return dev_branch(wf, ticket)


def version_regex(wf: WorkflowConfig) -> re.Pattern[str]:
    try:
        return re.compile(wf.version_regex)
    except re.error:
        return _DEFAULT_VERSION_RE


def parse_version(text: str, pattern: re.Pattern[str] | None = None) -> str | None:
    pat = pattern or _DEFAULT_VERSION_RE
    m = pat.search(text)
    return m.group(1) if m else None


def suggest_next_version(current: str | None) -> str:
    if not current:
        return "1"
    parts = current.split(".")
    try:
        parts[-1] = str(int(parts[-1]) + 1)
        return ".".join(parts)
    except ValueError:
        return f"{current}.1"


def bump_version_in_text(text: str, new_ver: str, pattern: re.Pattern[str] | None = None) -> tuple[str, bool]:
    pat = pattern or _DEFAULT_VERSION_RE

    def _repl(m: re.Match[str]) -> str:
        whole = m.group(0)
        old = m.group(1)
        return whole[: whole.rfind(old)] + new_ver

    new, n = pat.subn(_repl, text, count=1)
    return new, n > 0


def object_stem_from_path(path: str) -> str | None:
    kind = _classify(path)
    if kind in ("skip", "dml", "pdc", "sql"):
        return None
    up = path.replace("\\", "/").upper()
    if kind == "create" and "/TABLE/" in up:
        parts = path.replace("\\", "/").split("/")
        idx = next((i for i, x in enumerate(parts) if x.upper() == "TABLE"), None)
        if idx is not None and idx + 1 < len(parts):
            return parts[idx + 1].upper()
    if kind in ("seq", "index", "sp", "sf", "sps", "spb", "trg", "alter", "create"):
        return _stem(path)
    return None


def stems_from_paths(paths: list[str]) -> set[str]:
    out: set[str] = set()
    for p in paths:
        s = object_stem_from_path(p)
        if s:
            out.add(s)
    return out


def overlapping_stems(my_stems: set[str], other_stems: set[str]) -> set[str]:
    return my_stems & other_stems


def _ref_exists(repo: str, ref: str) -> bool:
    return _git_ok(repo, "rev-parse", "--verify", ref)


def _resolve_ref(repo: str, remote: str, branch: str, fallbacks: tuple[str, ...] = ()) -> str:
    tried = []
    for name in (branch, *fallbacks):
        for cand in (f"{remote}/{name}", name):
            tried.append(cand)
            if _ref_exists(repo, cand):
                return cand
    raise GitError(f"No se resolvió ref: {', '.join(tried)}")


def _fetch(repo: str, remote: str, branch: str) -> None:
    _git(repo, "fetch", remote, branch, check=False)


def _master_ref(cfg: Config) -> str:
    wf = cfg.workflow
    _fetch(cfg.repo_path, cfg.pr_remote, wf.master_branch)
    fb = []
    for alt in ("master", "main", "Master"):
        if alt.lower() != wf.master_branch.lower():
            fb.append(alt)
            _fetch(cfg.repo_path, cfg.pr_remote, alt)
    return _resolve_ref(cfg.repo_path, cfg.pr_remote, wf.master_branch, tuple(fb))


def _name_status(repo: str, a: str, b: str) -> list[str]:
    out = _git(repo, "diff", "--name-status", f"{a}...{b}", check=False)
    paths = []
    for ln in out.splitlines():
        parts = ln.split("\t")
        if len(parts) >= 2:
            paths.append(parts[-1].strip())
    return paths


def _show_file(repo: str, ref: str, path: str) -> str | None:
    r = subprocess.run(
        ["git", "-C", repo, "show", f"{ref}:{path}"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    return r.stdout if r.returncode == 0 else None


def _branch_has_merges(repo: str, base: str, head: str) -> list[str]:
    out = _git(repo, "rev-list", "--merges", f"{base}..{head}", check=False)
    return [ln.strip() for ln in out.splitlines() if ln.strip()]


def _is_ancestor(repo: str, tip: str, branch: str) -> bool:
    return _git_ok(repo, "merge-base", "--is-ancestor", tip, branch)


def is_feature_clean(repo: str, master: str, feature: str) -> tuple[bool, str]:
    if not _ref_exists(repo, feature):
        return False, "rama feature inexistente"
    if not _git_ok(repo, "merge-base", "--is-ancestor", master, feature):
        return False, "feature no desciende de Master (rebase necesario)"
    merges = _branch_has_merges(repo, master, feature)
    if merges:
        return False, f"feature tiene {len(merges)} merge commit(s) — posible contaminación"
    return True, "ok"


# compat nombre viejo
def is_promote_clean(repo: str, master: str, promote: str) -> tuple[bool, str]:
    return is_feature_clean(repo, master, promote)


@dataclass
class ObjectConflict:
    stem: str
    my_version: str | None
    other_version: str | None
    other_ref: str
    paths: list[str]


def _record_touched(cfg: Config, ticket: str, branch: str, paths: list[str], sha: str = "") -> None:
    wf = cfg.workflow
    user = _ticket_user(wf)
    key = ticket_key(ticket)
    for p in paths:
        stem = object_stem_from_path(p)
        if not stem:
            continue
        record_object_track(ObjectTrackEntry(
            ticket_user=user, ticket_key=key, branch=branch,
            stem=stem, path=p, event="touched", sha=sha,
        ))


def _prod_env_name(cfg: Config) -> str:
    for n, e in cfg.environments.items():
        if e.prod:
            return n
    return ""


def _print_deploy_hint(cfg: Config, ticket: str) -> None:
    feat = feature_branch(cfg.workflow, ticket)
    prod_env = _prod_env_name(cfg)
    say("INFO", "Siguiente:")
    say("INFO", f"  1) Push: git push -u {cfg.pr_remote} {feat}")
    say("INFO", f"  2) Abrir PR {feat} → {cfg.workflow.master_branch}")
    if prod_env:
        say("INFO", f"  3) Dry-run (admin): python main.py deploy --env {prod_env} --pr <N> --dry-run -y")


# --- commands ---

def cmd_start(cfg: Config, ticket: str, yes: bool = False) -> int:
    wf = cfg.workflow
    repo = cfg.repo_path
    key = ticket_key(ticket)
    feat = feature_branch(wf, ticket)
    master = _master_ref(cfg)

    say("INFO", f"Ticket {key}  user={_ticket_user(wf)}")
    say("INFO", f"  feature: {feat}  ← limpia (PR → {wf.master_branch})")
    say("INFO", f"  sandbox: {dev_branch(wf, ticket)}  ← solo si to-developer detecta conflicto")
    say("INFO", f"  base:    {master}")

    if not yes and not confirm([f"Crear {feat} desde {master}"]):
        return 0

    if _ref_exists(repo, feat):
        say("WARN", f"Ya existe {feat} — no se recrea.")
    else:
        _git(repo, "branch", feat, master)
        say("OK", f"Creada {feat}")

    _git(repo, "switch", feat)
    record_companion(CompanionEntry(action="start", ticket=key, detail=f"{feat} from {master}"))
    say("OK", f"Checkout {feat}. Use to-developer antes de Developer; ready-master antes de Master.")
    return 0


def cmd_to_developer(cfg: Config, ticket: str, yes: bool = False) -> int:
    """Crea {user}/{ticket}-dev solo si hay overlap de objetos vs Developer."""
    wf = cfg.workflow
    repo, remote = cfg.repo_path, cfg.pr_remote
    key = ticket_key(ticket)
    feat = feature_branch(wf, ticket)
    dbr = dev_branch(wf, ticket)
    if not _ref_exists(repo, feat):
        raise DeployError(f"No existe {feat}. Use: companion start --ticket {key}")

    _fetch(repo, remote, wf.developer_branch)
    master = _master_ref(cfg)
    dev = _resolve_ref(repo, remote, wf.developer_branch)

    my_paths = _name_status(repo, master, feat)
    other_paths = _name_status(repo, master, dev)
    overlap = overlapping_stems(stems_from_paths(my_paths), stems_from_paths(other_paths))

    say("INFO", f"to-developer {feat} vs {dev}")
    if not overlap:
        say("OK", "Sin overlap de objetos con Developer.")
        say("INFO", f"PR desde {feat} → {wf.developer_branch} (no hace falta rama -dev).")
        record_companion(CompanionEntry(action="to-developer", ticket=key, detail="no-overlap"))
        return 0

    say("WARN", f"Overlap ({len(overlap)}): {', '.join(sorted(overlap)[:20])}")
    say("INFO", "Se creará sandbox -dev. Considere: companion notify-owners")

    if _ref_exists(repo, dbr):
        say("WARN", f"Ya existe {dbr}")
    else:
        if not yes and not confirm([f"Crear {dbr} desde {feat}"]):
            return 0
        _git(repo, "branch", dbr, feat)
        say("OK", f"Creada {dbr}")

    _git(repo, "switch", dbr)
    tip = _git(repo, "rev-parse", "--short", dbr, check=False)
    _record_touched(cfg, key, dbr, my_paths, sha=tip)
    record_companion(CompanionEntry(action="to-developer", ticket=key, detail=f"created {dbr} overlap={len(overlap)}"))
    say("OK", f"Checkout {dbr}. Sync mergea Developer → -dev (dry-run por defecto).")
    say("INFO", "Cuando merges a Developer: companion track --ticket … --env developer --pr N")
    return 0


def cmd_sync(cfg: Config, ticket: str, dry_run: bool = True, yes: bool = False) -> int:
    wf = cfg.workflow
    repo, remote = cfg.repo_path, cfg.pr_remote
    key = ticket_key(ticket)
    dbr = dev_branch(wf, ticket)
    if not _ref_exists(repo, dbr):
        raise DeployError(f"No existe {dbr}. Use: companion to-developer --ticket {key}")

    _fetch(repo, remote, wf.developer_branch)
    dev = _resolve_ref(repo, remote, wf.developer_branch)
    _git(repo, "switch", dbr)

    paths = _name_status(repo, dbr, dev)
    stems = stems_from_paths(paths)
    say("INFO", f"Merge {dev} → {dbr}" + (" [dry-run]" if dry_run else ""))
    if stems:
        say("INFO", f"Objetos desde Developer: {', '.join(sorted(stems)[:20])}")
    else:
        say("INFO", "Sin archivos nuevos desde Developer (o ya al día).")

    if dry_run:
        say("WARN", "Dry-run: no se hizo merge. Use --apply.")
        return 0

    if not yes and not confirm([f"Merge {dev} into {dbr}"]):
        return 0

    r = subprocess.run(
        ["git", "-C", repo, "merge", "--no-edit", dev],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if r.returncode:
        say("ERR", "Conflicto de merge. Resuelva a mano.")
        say("ERR", (r.stdout or r.stderr or "").strip()[:500])
        record_companion(CompanionEntry(action="sync", ticket=key, success=False, detail="merge conflict"))
        return 1
    say("OK", "Sync OK. La feature (sin -dev) no se tocó.")
    record_companion(CompanionEntry(action="sync", ticket=key, detail=f"merged {dev}"))
    return 0


def cmd_conflicts(cfg: Config, ticket: str, vs: str) -> int:
    wf = cfg.workflow
    repo, remote = cfg.repo_path, cfg.pr_remote
    key = ticket_key(ticket)
    feat = feature_branch(wf, ticket)
    dbr = dev_branch(wf, ticket)
    head = feat if _ref_exists(repo, feat) else dbr
    if not _ref_exists(repo, head):
        raise DeployError(f"No hay rama {feat} ni {dbr}")

    vs_map = {
        "developer": wf.developer_branch,
        "integracion": wf.integracion_branch,
        "master": wf.master_branch,
    }
    vkey = vs.strip().lower()
    if vkey not in vs_map:
        raise DeployError(f"--vs debe ser developer|integracion|master (got {vs})")
    vs_branch = vs_map[vkey]

    _fetch(repo, remote, vs_branch)
    master = _master_ref(cfg)
    other = _resolve_ref(repo, remote, vs_branch)

    my_paths = _name_status(repo, master, head)
    other_paths = _name_status(repo, master, other)
    my_stems = stems_from_paths(my_paths)
    other_stems = stems_from_paths(other_paths)
    overlap = overlapping_stems(my_stems, other_stems)

    say("INFO", f"Ticket {key} ({head}) vs {other}")
    say("INFO", f"Mis objetos: {len(my_stems)} | En {vs_branch}: {len(other_stems)} | Overlap: {len(overlap)}")

    if not overlap:
        say("OK", "Sin conflictos semánticos de objetos.")
        return 0

    # ponytail: no parsear versión de comentarios (estilos heterogéneos); el solape de stem basta
    conflict_objs: list[tuple[str, str]] = []
    for stem in sorted(overlap):
        my_p = [p for p in my_paths if object_stem_from_path(p) == stem]
        path = my_p[0] if my_p else ""
        say("WARN", f"  {stem}: {', '.join(my_p[:3]) or path}")
        conflict_objs.append((stem, path))
    say("INFO", "Si el otro pasa a Master primero → rebase (ready-master) sobre Master nuevo.")
    record_companion(CompanionEntry(action="conflicts", ticket=key, detail=f"vs={vs_branch} overlap={len(overlap)}"))

    # Correo solo al autor (no coordinador)
    if cfg.email.enabled:
        from .notify import NotifyContext, NotifyObject, send_notification
        an, ae = commit_author(repo, head)
        objs = [
            NotifyObject(name=stem, path=path, detail="modificado en ambas ramas")
            for stem, path in conflict_objs
        ]
        send_notification(cfg, NotifyContext(
            kind="conflict",
            ticket=key,
            source_branch=head,
            vs_branch=vs_branch,
            branch=head,
            source_label=f"{head} vs {vs_branch}",
            ref=head,
            commit_author=an,
            commit_email=ae,
            objects=objs,
            success=False,
        ))
    return 1


def cmd_version_suggest(cfg: Config, ticket: str, path: str | None = None) -> int:
    wf = cfg.workflow
    repo = cfg.repo_path
    master = _master_ref(cfg)
    feat = feature_branch(wf, ticket)
    dbr = dev_branch(wf, ticket)
    head = feat if _ref_exists(repo, feat) else dbr
    if not _ref_exists(repo, head):
        raise DeployError(f"No existe {feat} ni {dbr}")

    paths = [path] if path else _name_status(repo, master, head)
    pat = version_regex(wf)
    n = 0
    for p in paths:
        if object_stem_from_path(p) is None and not path:
            continue
        master_txt = _show_file(repo, master, p)
        head_txt = _show_file(repo, head, p)
        if head_txt is None and not path:
            continue
        mv = parse_version(master_txt or "", pat)
        hv = parse_version(head_txt or "", pat)
        nxt = suggest_next_version(mv)
        say("INFO", f"{p}: Master v={mv or '(ninguna)'} | rama v={hv or '(ninguna)'} → sugerida v={nxt}")
        n += 1
    if n == 0:
        say("WARN", "Sin archivos con -- Version: parseable o sin diff vs Master.")
    say("WARN", "version es legacy: los comentarios de versión no son fiables en este repo.")
    say("INFO", "Conflictos usan solape de objetos, no números de comentario.")
    return 0


def _diverged_stems(repo: str, master: str, feature: str) -> set[str]:
    """Stems tocados en feature y también en Master desde el merge-base."""
    mb = _git(repo, "merge-base", master, feature, check=False).strip()
    if not mb:
        return set()
    mine = stems_from_paths(_name_status(repo, mb, feature))
    theirs = stems_from_paths(_name_status(repo, mb, master))
    return overlapping_stems(mine, theirs)


def cmd_ready_master(cfg: Config, ticket: str, dry_run: bool = True, yes: bool = False,
                     bump: bool = False) -> int:
    """Rebase feature sobre Master si no hay overlap de objetos divergentes. Sin cherry-pick."""
    wf = cfg.workflow
    repo, remote = cfg.repo_path, cfg.pr_remote
    key = ticket_key(ticket)
    feat = feature_branch(wf, ticket)
    if not _ref_exists(repo, feat):
        raise DeployError(f"No existe {feat}. Use: companion start --ticket {key}")

    master = _master_ref(cfg)
    overlap = _diverged_stems(repo, master, feat)
    if overlap:
        say("ERR", f"Overlap con cambios en Master: {', '.join(sorted(overlap)[:20])}")
        say("INFO", "Resuelva / notify-owners; rebase no se ejecuta automáticamente.")
        record_companion(CompanionEntry(action="ready-master", ticket=key, success=False,
                                        detail=f"overlap={len(overlap)}"))
        return 1

    commits = _git(repo, "rev-list", "--count", f"{master}..{feat}", check=False).strip() or "0"
    say("INFO", f"ready-master: rebase {feat} onto {master} ({commits} commit(s) por delante)")

    if dry_run:
        log = _git(repo, "log", "--oneline", f"{master}..{feat}", check=False)
        for ln in log.splitlines()[:15]:
            say("INFO", f"  {ln}")
        say("WARN", "Dry-run: no se hizo rebase. Use --apply.")
        _print_deploy_hint(cfg, ticket)
        return 0

    if not yes and not confirm([f"git rebase {master} sobre {feat}"]):
        return 0

    _git(repo, "switch", feat)
    r = subprocess.run(
        ["git", "-C", repo, "rebase", master],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if r.returncode:
        say("ERR", "Rebase falló. Resuelva a mano o: git rebase --abort")
        say("ERR", (r.stdout or r.stderr or "")[:400])
        subprocess.run(["git", "-C", repo, "rebase", "--abort"], capture_output=True)
        record_companion(CompanionEntry(action="ready-master", ticket=key, success=False, detail="rebase fail"))
        return 1

    if bump:
        _bump_versions_on_feature(cfg, master, feat)

    clean, reason = is_feature_clean(repo, master, feat)
    say("OK" if clean else "WARN", f"Feature {'limpia' if clean else 'dudosa'}: {reason}")
    tip = _git(repo, "rev-parse", "--short", feat, check=False)
    paths = _name_status(repo, master, feat)
    _record_touched(cfg, key, feat, paths, sha=tip)
    record_companion(CompanionEntry(action="ready-master", ticket=key, detail=f"rebase ok clean={clean}"))
    say("INFO", "Tras merge a Master: companion track --env master --pr N  (y cleanup cuando aplique)")
    _print_deploy_hint(cfg, ticket)
    return 0


def cmd_prepare_promote(cfg: Config, ticket: str, dry_run: bool = True, yes: bool = False,
                        bump: bool = False) -> int:
    """Alias de ready-master (sin cherry-pick)."""
    return cmd_ready_master(cfg, ticket, dry_run=dry_run, yes=yes, bump=bump)


def _bump_versions_on_feature(cfg: Config, master: str, feat: str) -> None:
    repo = cfg.repo_path
    pat = version_regex(cfg.workflow)
    paths = _name_status(repo, master, feat)
    changed = 0
    for p in paths:
        if object_stem_from_path(p) is None:
            continue
        fp = Path(repo) / p
        if not fp.is_file():
            continue
        text = fp.read_text(encoding="utf-8", errors="replace")
        mv = parse_version(_show_file(repo, master, p) or "", pat)
        nxt = suggest_next_version(mv)
        new_text, ok = bump_version_in_text(text, nxt, pat)
        if ok and new_text != text:
            fp.write_text(new_text, encoding="utf-8")
            changed += 1
            say("INFO", f"  version bump {p}: → v={nxt}")
    if changed:
        _git(repo, "add", "-u")
        _git(repo, "commit", "-m", f"companion: bump versiones ({changed} archivo(s))", check=False)
        say("OK", f"Bump de versión en {changed} archivo(s).")


def cmd_notify_owners(cfg: Config, ticket: str) -> int:
    wf = cfg.workflow
    repo, remote = cfg.repo_path, cfg.pr_remote
    key = ticket_key(ticket)
    feat = feature_branch(wf, ticket)
    dbr = dev_branch(wf, ticket)
    head = feat if _ref_exists(repo, feat) else dbr
    if not _ref_exists(repo, head):
        raise DeployError(f"No existe feature/-dev para {key}")

    _fetch(repo, remote, wf.developer_branch)
    master = _master_ref(cfg)
    dev = _resolve_ref(repo, remote, wf.developer_branch)

    paths = _name_status(repo, master, head)
    stems = stems_from_paths(paths)
    if not stems:
        say("WARN", "Sin objetos en el diff vs Master.")
        return 0

    say("INFO", f"Objetos: {', '.join(sorted(stems))}")
    out = _git(repo, "log", "--format=%h|%an|%ae|%s", f"{master}..{dev}", "--", *paths[:50], check=False)
    seen: set[str] = set()
    n = 0
    for ln in out.splitlines():
        if not ln.strip() or "|" not in ln:
            continue
        parts = ln.split("|", 3)
        if len(parts) < 4:
            continue
        h, name, email, subj = parts
        k = email or name
        if k in seen:
            continue
        seen.add(k)
        say("WARN", f"  Avisar: {name} <{email}> — {h} {subj[:60]}")
        n += 1
    if n == 0:
        say("OK", "Nadie más tocó esos paths en Developer vs Master.")
    else:
        say("INFO", f"{n} autor(es) potencialmente afectados.")
    record_companion(CompanionEntry(action="notify-owners", ticket=key, detail=f"authors={n}"))
    return 0


def _refresh_landed(cfg: Config, ticket: str) -> None:
    wf = cfg.workflow
    repo, remote = cfg.repo_path, cfg.pr_remote
    key = ticket_key(ticket)
    user = _ticket_user(wf)
    feat = feature_branch(wf, ticket)
    dbr = dev_branch(wf, ticket)
    if not _ref_exists(repo, feat) and not _ref_exists(repo, dbr):
        return
    tip_feat = feat if _ref_exists(repo, feat) else dbr
    tip = _git(repo, "rev-parse", tip_feat, check=False).strip()

    checks = [
        ("landed_developer", wf.developer_branch),
        ("landed_integracion", wf.integracion_branch),
        ("landed_master", wf.master_branch),
    ]
    master = _master_ref(cfg)
    paths = _name_status(repo, master, tip_feat) if _ref_exists(repo, tip_feat) else []
    stems = stems_from_paths(paths) or {"(branch)"}

    for event, branch in checks:
        try:
            _fetch(repo, remote, branch)
            ref = _resolve_ref(repo, remote, branch)
        except GitError:
            continue
        if not _is_ancestor(repo, tip, ref):
            continue
        for stem in stems:
            record_object_track(ObjectTrackEntry(
                ticket_user=user, ticket_key=key, branch=tip_feat,
                stem=stem if stem != "(branch)" else "",
                event=event, sha=tip[:12], env=branch,
            ))


def cmd_status(cfg: Config, ticket: str) -> int:
    wf = cfg.workflow
    repo, remote = cfg.repo_path, cfg.pr_remote
    key = ticket_key(ticket)
    feat = feature_branch(wf, ticket)
    dbr = dev_branch(wf, ticket)

    _fetch(repo, remote, wf.developer_branch)
    master = _master_ref(cfg)
    try:
        dev = _resolve_ref(repo, remote, wf.developer_branch)
    except GitError:
        dev = ""

    say("INFO", f"Ticket {key}  user={_ticket_user(wf)}")
    for label, name in (("feature", feat), ("sandbox -dev", dbr)):
        if _ref_exists(repo, name):
            tip = _git(repo, "rev-parse", "--short", name)
            say("OK", f"  {label}: {name} @ {tip}")
        else:
            say("WARN", f"  {label}: (no existe)")

    if _ref_exists(repo, feat):
        paths = _name_status(repo, master, feat)
        stems = stems_from_paths(paths)
        say("INFO", f"  objetos vs Master: {', '.join(sorted(stems)) or '(ninguno)'}")
        tip = _git(repo, "rev-parse", feat).strip()
        _record_touched(cfg, key, feat, paths, sha=tip[:12])
        clean, reason = is_feature_clean(repo, master, feat)
        say("OK" if clean else "WARN", f"  feature: {reason}")
        if _is_ancestor(repo, tip, master):
            say("OK", "  tip ya en Master → companion cleanup --ticket " + key)
        if dev and _ref_exists(repo, dbr):
            dt = _git(repo, "rev-parse", dbr).strip()
            say("INFO", f"  -dev en Developer: {'si' if _is_ancestor(repo, dt, dev) else 'no'}")

    _refresh_landed(cfg, key)
    _print_deploy_hint(cfg, ticket)
    return 0


def cmd_track(cfg: Config, ticket: str = "", pr: int | None = None, env: str = "",
              stem: str = "", refresh: bool = False) -> int:
    """Trazabilidad Git (ledger) + Oracle (deploy_audit)."""
    if ticket:
        key = ticket_key(ticket)
        if refresh:
            _refresh_landed(cfg, key)
        rows = [r for r in read_object_track()
                if r.get("ticket_key") == key
                and (not stem or r.get("stem", "").upper() == stem.upper())]
        say("INFO", f"=== Git ledger ticket={key}" + (f" stem={stem}" if stem else "") + " ===")
        if not rows:
            say("WARN", "Sin eventos en object_track.jsonl (corra status / ready-master).")
        else:
            for r in rows[-40:]:
                say("INFO", f"  {r.get('ts','')} {r.get('event','')} {r.get('stem','')} "
                            f"env={r.get('env','')} pr={r.get('pr')} sha={r.get('sha','')[:8]} "
                            f"br={r.get('branch','')}")

        if env and pr is not None:
            user = _ticket_user(cfg.workflow)
            record_object_track(ObjectTrackEntry(
                ticket_user=user, ticket_key=key, branch=feature_branch(cfg.workflow, key),
                stem=stem or "", event=f"landed_{env.strip().lower()}", env=env, pr=pr,
            ))
            say("OK", f"Registrado landed_{env} pr=#{pr}")

    if pr is not None:
        say("INFO", f"=== Oracle deploy_audit PR #{pr} ===")
        rows = deploys_for_pr(pr)
        envs = sorted(cfg.environments.keys())
        if not envs:
            say("WARN", "Sin ambientes en config.")
        for en in envs:
            hits = [r for r in rows if (r.get("env") or "").lower() == en]
            if not hits:
                say("WARN", f"  {en}: nunca")
                continue
            last = hits[-1]
            if last.get("dry_run"):
                kind = "dry-run"
            elif last.get("success"):
                kind = "OK"
            else:
                kind = "FAIL"
            say("INFO", f"  {en}: {kind} @ {last.get('ts','')} ref={str(last.get('ref',''))[:12]}")
        if not rows:
            say("WARN", "Sin filas de deploy para ese PR (¿pasó por Git Manager?).")
    elif not ticket:
        raise DeployError("Indique --ticket y/o --pr")
    return 0


def cleanup_candidates(cfg: Config, ticket: str | None = None, stale: bool = False) -> list[tuple[str, str]]:
    """Lista (rama, razón) borrables."""
    wf = cfg.workflow
    repo, remote = cfg.repo_path, cfg.pr_remote
    master = _master_ref(cfg)
    try:
        _fetch(repo, remote, wf.developer_branch)
        dev = _resolve_ref(repo, remote, wf.developer_branch)
    except GitError:
        dev = ""

    out: list[tuple[str, str]] = []
    names: list[str] = []
    if stale:
        user = (wf.ticket_user or "").strip()
        if not user:
            raise DeployError("ticket_user requerido para --stale")
        raw = _git(repo, "for-each-ref", "--format=%(refname:short)", "refs/heads/", check=False)
        for ln in raw.splitlines():
            br = ln.strip()
            if br.startswith(f"{user}/"):
                names.append(br)
    else:
        assert ticket
        feat = feature_branch(wf, ticket)
        dbr = dev_branch(wf, ticket)
        if _ref_exists(repo, dbr):
            names.append(dbr)
        if _ref_exists(repo, feat):
            names.append(feat)

    cur = _git(repo, "branch", "--show-current", check=False).strip()
    for br in names:
        if br == cur:
            continue
        tip = _git(repo, "rev-parse", br, check=False).strip()
        if not tip:
            continue
        if br.endswith("-dev"):
            if dev and _is_ancestor(repo, tip, dev):
                out.append((br, f"tip ancestro de {wf.developer_branch}"))
        else:
            if _is_ancestor(repo, tip, master):
                out.append((br, f"tip ancestro de {wf.master_branch}"))
    return out


def cmd_cleanup(cfg: Config, ticket: str = "", dry_run: bool = True, yes: bool = False,
                stale: bool = False) -> int:
    cands = cleanup_candidates(cfg, ticket=ticket or None, stale=stale)
    if not cands:
        say("OK", "Nada que limpiar.")
        return 0
    say("INFO", "Candidatas a borrar:")
    for br, reason in cands:
        say("INFO", f"  {br} — {reason}")
    if dry_run:
        say("WARN", "Dry-run. Use --apply para borrar.")
        return 0
    if not yes and not confirm([f"Borrar {len(cands)} rama(s)"]):
        return 0
    repo, remote = cfg.repo_path, cfg.pr_remote
    for br, _ in cands:
        _git(repo, "branch", "-d", br, check=False)
        _git(repo, "push", remote, "--delete", br, check=False)
        say("OK", f"Borrada {br}")
        record_companion(CompanionEntry(action="cleanup", ticket=ticket_key(ticket) if ticket else "",
                                        detail=br))
    return 0


def assert_prod_promote_safe(cfg: Config, ref: str, source_branch: str = "") -> None:
    """Guardrail prod: bloquea *-dev e integrate/*; exige feature limpia vs Master."""
    wf = cfg.workflow
    repo = cfg.repo_path
    br = (source_branch or "").strip()
    if not br:
        br = _git(repo, "name-rev", "--name-only", ref, check=False) or ""
        br = br.split("~")[0].split("^")[0]

    low = br.lower()
    for prefix in (f"remotes/{cfg.pr_remote}/", "remotes/origin/", f"{cfg.pr_remote}/", "origin/"):
        if low.startswith(prefix.lower()):
            low = low[len(prefix):]
            break

    if low.endswith("-dev") or low.startswith(wf.integrate_prefix.lower()):
        raise DeployError(
            f"Deploy a producción desde '{br}' (sandbox -dev / integrate). "
            f"Use la rama feature {{user}}/{{ticket}} rebaseada sobre Master."
        )

    # solo validar limpieza si parece rama de ticket (user/key) o legacy promote/
    user = (wf.ticket_user or "").strip().lower()
    looks_feature = ("/" in low and not low.endswith("-dev")) or low.startswith(wf.promote_prefix.lower())
    if user and low.startswith(user + "/"):
        looks_feature = True
    if not looks_feature:
        return

    try:
        master = _master_ref(cfg)
    except GitError:
        return

    head = br if _ref_exists(repo, br) else ref
    clean, reason = is_feature_clean(repo, master, head)
    if not clean:
        raise DeployError(
            f"Feature no limpia ({reason}). "
            f"Ejecute: companion ready-master --ticket … --apply"
        )


def record_deploy_objects(cfg: Config, env_name: str, paths: list[str], pr: int | None,
                          sha: str, ticket_hint: str = "") -> None:
    """Hook post-deploy: eventos deployed en object_track."""
    user = (cfg.workflow.ticket_user or "").strip()
    key = ticket_key(ticket_hint) if ticket_hint else ""
    for p in paths:
        stem = object_stem_from_path(p)
        if not stem:
            continue
        record_object_track(ObjectTrackEntry(
            ticket_user=user, ticket_key=key, branch="",
            stem=stem, path=p, event="deployed", env=env_name,
            sha=sha[:12] if sha else "", pr=pr,
        ))


def run_companion_cli(cfg: Config, argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="companion", description="Git Companion (feature / -dev)")
    sub = p.add_subparsers(dest="ccmd", required=True)

    s = sub.add_parser("start", help="Crear {user}/{ticket} desde Master")
    s.add_argument("--ticket", required=True)
    s.add_argument("-y", action="store_true")

    td = sub.add_parser("to-developer", help="Crear -dev solo si hay conflicto vs Developer")
    td.add_argument("--ticket", required=True)
    td.add_argument("-y", action="store_true")

    sy = sub.add_parser("sync", help="Merge Developer → -dev (default dry-run)")
    sy.add_argument("--ticket", required=True)
    sy.add_argument("--apply", action="store_true")
    sy.add_argument("-y", action="store_true")

    c = sub.add_parser("conflicts", help="Overlap de objetos vs Developer|Integracion|Master")
    c.add_argument("--ticket", required=True)
    c.add_argument("--vs", default="developer")

    v = sub.add_parser("version", help="Sugerir siguiente versión vs Master")
    v.add_argument("--ticket", required=True)
    v.add_argument("--path", default="")

    rm = sub.add_parser("ready-master", help="Rebase feature sobre Master (sin cherry-pick)")
    rm.add_argument("--ticket", required=True)
    rm.add_argument("--apply", action="store_true")
    rm.add_argument("--bump", action="store_true",
                    help="Legacy: intentar bump de comentarios -- Version: (off por defecto)")
    rm.add_argument("-y", action="store_true")

    pp = sub.add_parser("prepare-promote", help="Alias de ready-master")
    pp.add_argument("--ticket", required=True)
    pp.add_argument("--apply", action="store_true")
    pp.add_argument("--bump", action="store_true",
                    help="Legacy: intentar bump de comentarios -- Version: (off por defecto)")
    pp.add_argument("-y", action="store_true")

    n = sub.add_parser("notify-owners", help="Autores en Developer afectados")
    n.add_argument("--ticket", required=True)

    st = sub.add_parser("status", help="Estado feature / -dev")
    st.add_argument("--ticket", required=True)

    tr = sub.add_parser("track", help="Trazabilidad Git ledger + Oracle deploy_audit")
    tr.add_argument("--ticket", default="")
    tr.add_argument("--pr", type=int, default=0)
    tr.add_argument("--env", default="", help="developer|integracion|master al registrar landed_*")
    tr.add_argument("--stem", default="")
    tr.add_argument("--refresh", action="store_true")

    cl = sub.add_parser("cleanup", help="Borrar feature/-dev ya integradas (dry-run default)")
    cl.add_argument("--ticket", default="")
    cl.add_argument("--stale", action="store_true")
    cl.add_argument("--apply", action="store_true")
    cl.add_argument("-y", action="store_true")

    args = p.parse_args(argv)
    try:
        if args.ccmd == "start":
            return cmd_start(cfg, args.ticket, args.y)
        if args.ccmd == "to-developer":
            return cmd_to_developer(cfg, args.ticket, args.y)
        if args.ccmd == "sync":
            return cmd_sync(cfg, args.ticket, dry_run=not args.apply, yes=args.y)
        if args.ccmd == "conflicts":
            return cmd_conflicts(cfg, args.ticket, args.vs)
        if args.ccmd == "version":
            return cmd_version_suggest(cfg, args.ticket, args.path or None)
        if args.ccmd in ("ready-master", "prepare-promote"):
            return cmd_ready_master(cfg, args.ticket, dry_run=not args.apply,
                                    yes=args.y, bump=args.bump)
        if args.ccmd == "notify-owners":
            return cmd_notify_owners(cfg, args.ticket)
        if args.ccmd == "status":
            return cmd_status(cfg, args.ticket)
        if args.ccmd == "track":
            return cmd_track(cfg, ticket=args.ticket, pr=args.pr or None, env=args.env,
                             stem=args.stem, refresh=args.refresh)
        if args.ccmd == "cleanup":
            if not args.stale and not args.ticket:
                raise DeployError("Indique --ticket o --stale")
            return cmd_cleanup(cfg, ticket=args.ticket, dry_run=not args.apply,
                               yes=args.y, stale=args.stale)
    except (DeployError, GitError) as e:
        say("ERR", str(e))
        return 1
    return 0
