"""config.json: carga, guardado y comandos CLI de configuración."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field, asdict
from pathlib import Path

from .core import DeployError, OracleConfigError, ask, ask_secret, clear_screen, mask, say

# Raíz del repo (config.json, logs/, locks) — no el paquete gm/
ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config.json"
EXAMPLE_PATH = ROOT / "config.example.json"


@dataclass
class Oracle:
    dsn: str = ""; user: str = ""; password: str = ""; schema: str = ""
    def ok(self) -> bool:
        return bool(self.dsn and self.user and self.password)
    def owner(self) -> str:
        """Esquema dueño de objetos DDL (p. ej. MRD). Por defecto el usuario de conexión."""
        return (self.schema or self.user).strip()


def resolve_oracle(ora: Oracle, env_name: str = "") -> Oracle:
    """Pide user/password en terminal si faltan. No modifica config.json."""
    if not ora.dsn.strip():
        raise OracleConfigError(
            f"DSN no configurado para '{env_name}'. "
            f"Use: config env oracle {env_name} --dsn <dsn> --user ... --password ..."
        )
    need_user = not ora.user.strip()
    need_pwd = not ora.password
    if not need_user and not need_pwd:
        return ora
    if not sys.stdin.isatty():
        raise OracleConfigError(
            f"Usuario/password no configurados para '{env_name}'. "
            f"Use: config env oracle {env_name} --dsn ... --user ... --password ..."
        )
    tag = f" ({env_name})" if env_name else ""
    clear_screen()
    say("INFO", f"Oracle{tag}: ingrese credenciales (solo esta sesión, no se guardan)")
    user = ask("  Usuario: ") if need_user else ora.user
    if not user.strip():
        raise OracleConfigError("Usuario Oracle requerido.")
    password = ask_secret("  Password: ") if need_pwd else ora.password
    if need_pwd and not password:
        raise OracleConfigError("Password Oracle requerido.")
    return Oracle(ora.dsn, user.strip(), password, ora.schema)

@dataclass
class EmailArea:
    """Área / equipo: un coordinador y los autores que le corresponden."""
    id: str = ""
    label: str = ""
    coordinator: str = ""
    authors: list[str] = field(default_factory=list)


@dataclass
class EmailConfig:
    enabled: bool = False
    provider: str = "smtp"  # smtp | http
    # SMTP
    smtp_host: str = ""
    smtp_port: int = 587
    use_tls: bool = True
    user: str = ""
    password: str = ""
    from_addr: str = ""
    # HTTP relay (POST JSON al endpoint; el servicio envía el correo)
    endpoint: str = ""
    api_token: str = ""
    # on_failure_only / attach / coordinators
    on_failure_only: bool = False
    attach_log: bool = True
    coordinators_always: list[str] = field(default_factory=list)  # gerentes / siempre en copia
    areas: dict[str, EmailArea] = field(default_factory=dict)
    # legacy flat map (se migra a areas al cargar si areas vacío)
    coordinators_by_author: dict[str, str] = field(default_factory=dict)


@dataclass
class Environment:
    branch: str = ""; base_branch: str = ""
    oracle: Oracle = field(default_factory=Oracle)
    prod: bool = False  # exige confirmación tipada (salvo -y)
    sandbox: bool = False  # si true, compile de prueba en sandbox_schema antes del deploy real
    sandbox_schema: str = ""  # p.ej. MRD_SBX (debe existir en Oracle)


@dataclass
class TrazaConfig:
    """Bloquea PL/SQL con identificadores *traza* no comentados."""
    enabled: bool = True  # si false, no escanea
    allow: bool = False   # si true, solo WARN (equivale a --allow-traza)


@dataclass
class WorkflowConfig:
    """Ramas del flujo ticket: Master verdad; Developer/Integracion sandboxes."""
    master_branch: str = "Master"
    developer_branch: str = "Developer"
    integracion_branch: str = "Integracion"
    ticket_user: str = ""  # prefijo ramas: {ticket_user}/{ticket}
    integrate_prefix: str = "integrate/"  # legacy
    promote_prefix: str = "promote/"  # legacy
    # Primera captura = número de versión (group 1)
    version_regex: str = r"(?i)(?:--\s*)?(?:version|versi[oó]n|ver)\s*[=:]\s*v?(\d+(?:\.\d+)*)"


@dataclass
class Config:
    repo_path: str = r"C:\git\rd_tron2000_mrd"
    role: str = "dev"  # admin | dev — solo admin usa Deployer
    stop_on_error: bool = True
    fetch_on_checkout: bool = True
    dry_run: bool = False
    pr_provider: str = "auto"  # auto | bitbucket | github
    pr_remote: str = "origin"
    pr_api_user: str = ""
    pr_api_token: str = ""
    email: EmailConfig = field(default_factory=EmailConfig)
    traza: TrazaConfig = field(default_factory=TrazaConfig)
    workflow: WorkflowConfig = field(default_factory=WorkflowConfig)
    environments: dict[str, Environment] = field(default_factory=dict)

    def env(self, name: str) -> Environment:
        k = name.strip().lower()
        if k not in self.environments:
            raise DeployError(f"Ambiente '{name}' no existe.")
        return self.environments[k]

    def is_admin(self) -> bool:
        return (self.role or "dev").strip().lower() == "admin"


def require_admin(cfg: Config) -> None:
    if not cfg.is_admin():
        raise DeployError("Deployer solo disponible con role=admin en config.json.")


def _slug_area(value: str) -> str:
    s = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in value.strip().lower())
    while "--" in s:
        s = s.replace("--", "-")
    return s.strip("-_") or "area"


def _areas_from_coord(coord: dict) -> dict[str, EmailArea]:
    """JSON coordinators.areas (+ migrate by_author)."""
    areas: dict[str, EmailArea] = {}
    raw = coord.get("areas")
    if isinstance(raw, dict):
        for k, v in raw.items():
            if not isinstance(v, dict):
                continue
            aid = _slug_area(str(v.get("id") or k))
            authors = v.get("authors") or []
            areas[aid] = EmailArea(
                id=aid,
                label=(v.get("label") or v.get("name") or aid).strip() or aid,
                coordinator=(v.get("coordinator") or "").strip(),
                authors=[str(a).strip() for a in authors if str(a).strip()],
            )
    elif isinstance(raw, list):
        for v in raw:
            if not isinstance(v, dict):
                continue
            aid = _slug_area(str(v.get("id") or v.get("label") or "area"))
            authors = v.get("authors") or []
            areas[aid] = EmailArea(
                id=aid,
                label=(v.get("label") or v.get("name") or aid).strip() or aid,
                coordinator=(v.get("coordinator") or "").strip(),
                authors=[str(a).strip() for a in authors if str(a).strip()],
            )

    if areas:
        return areas

    # Migración: by_author {autor: coord} → un área por coordinador
    by_author = coord.get("by_author") or {}
    buckets: dict[str, list[str]] = {}
    for author, coord_email in by_author.items():
        c = str(coord_email).strip()
        a = str(author).strip()
        if not c or not a:
            continue
        buckets.setdefault(c, []).append(a)
    for i, (coord_email, authors) in enumerate(buckets.items(), 1):
        aid = _slug_area(coord_email.split("@", 1)[0] or f"area{i}")
        if aid in areas:
            aid = f"{aid}-{i}"
        areas[aid] = EmailArea(
            id=aid,
            label=aid,
            coordinator=coord_email,
            authors=authors,
        )
    return areas


def _by_author_from_areas(areas: dict[str, EmailArea]) -> dict[str, str]:
    """Áreas → mapa plano (compat / JSON legacy)."""
    out: dict[str, str] = {}
    for area in areas.values():
        if not area.coordinator.strip():
            continue
        for author in area.authors:
            if author.strip():
                out[author.strip()] = area.coordinator.strip()
    return out


def _email_from_dict(d: dict | None) -> EmailConfig:
    d = d or {}
    coord = d.get("coordinators") or {}
    by_author = coord.get("by_author") or {}
    areas = _areas_from_coord(coord)
    provider = (d.get("provider") or "smtp").strip().lower()
    if provider not in ("smtp", "http"):
        provider = "smtp"
    return EmailConfig(
        enabled=bool(d.get("enabled", False)),
        provider=provider,
        smtp_host=d.get("smtp_host", ""),
        smtp_port=int(d.get("smtp_port", 587)),
        use_tls=bool(d.get("use_tls", True)),
        user=d.get("user", ""),
        password=d.get("password", ""),
        from_addr=d.get("from", d.get("from_addr", "")),
        endpoint=d.get("endpoint", ""),
        api_token=d.get("api_token", ""),
        on_failure_only=bool(d.get("on_failure_only", False)),
        attach_log=bool(d.get("attach_log", True)),
        coordinators_always=list(coord.get("always") or []),
        areas=areas,
        coordinators_by_author=(
            {str(k): str(v) for k, v in by_author.items()}
            if by_author else _by_author_from_areas(areas)
        ),
    )


def _traza_from_dict(d: dict | None) -> TrazaConfig:
    d = d or {}
    return TrazaConfig(
        enabled=bool(d.get("enabled", True)),
        allow=bool(d.get("allow", False)),
    )


def _workflow_from_dict(d: dict | None) -> WorkflowConfig:
    d = d or {}
    base = WorkflowConfig()
    return WorkflowConfig(
        master_branch=(d.get("master_branch") or base.master_branch).strip() or base.master_branch,
        developer_branch=(d.get("developer_branch") or base.developer_branch).strip() or base.developer_branch,
        integracion_branch=(d.get("integracion_branch") or base.integracion_branch).strip() or base.integracion_branch,
        ticket_user=(d.get("ticket_user") or base.ticket_user).strip(),
        integrate_prefix=(d.get("integrate_prefix") or base.integrate_prefix),
        promote_prefix=(d.get("promote_prefix") or base.promote_prefix),
        version_regex=(d.get("version_regex") or base.version_regex),
    )


def _from_dict(d: dict) -> Config:
    """JSON → Config."""
    pr = d.get("pr") or {}
    envs = {}
    for n, e in (d.get("environments") or {}).items():
        o = e.get("oracle") or {}
        envs[n.lower()] = Environment(
            branch=e.get("branch", ""),
            base_branch=e.get("base_branch", e.get("branch", "")),
            oracle=Oracle(o.get("dsn", ""), o.get("user", ""), o.get("password", ""), o.get("schema", "")),
            prod=bool(e.get("prod", n.lower() == "mrd")),
            sandbox=bool(e.get("sandbox", False)),
            sandbox_schema=(e.get("sandbox_schema") or "").strip(),
        )
    role = (d.get("role") or "dev").strip().lower()
    if role not in ("admin", "dev"):
        role = "dev"
    return Config(
        repo_path=d.get("repo_path", Config.repo_path),
        role=role,
        stop_on_error=d.get("stop_on_error", True),
        fetch_on_checkout=d.get("fetch_on_checkout", True),
        dry_run=d.get("dry_run", False),
        pr_provider=pr.get("provider", "auto"),
        pr_remote=pr.get("remote", "origin"),
        pr_api_user=pr.get("api_user", ""),
        pr_api_token=pr.get("api_token", ""),
        email=_email_from_dict(d.get("email")),
        traza=_traza_from_dict(d.get("traza")),
        workflow=_workflow_from_dict(d.get("workflow")),
        environments=envs,
    )


def _to_dict(c: Config) -> dict:
    """Config → JSON."""
    return {
        "repo_path": c.repo_path,
        "role": c.role if c.role in ("admin", "dev") else "dev",
        "stop_on_error": c.stop_on_error,
        "fetch_on_checkout": c.fetch_on_checkout,
        "dry_run": c.dry_run,
        "pr": {
            "provider": c.pr_provider,
            "remote": c.pr_remote,
            "api_user": c.pr_api_user,
            "api_token": c.pr_api_token,
        },
        "email": {
            "enabled": c.email.enabled,
            "provider": c.email.provider,
            "smtp_host": c.email.smtp_host,
            "smtp_port": c.email.smtp_port,
            "use_tls": c.email.use_tls,
            "user": c.email.user,
            "password": c.email.password,
            "from": c.email.from_addr,
            "endpoint": c.email.endpoint,
            "api_token": c.email.api_token,
            "on_failure_only": c.email.on_failure_only,
            "attach_log": c.email.attach_log,
            "coordinators": {
                "always": c.email.coordinators_always,
                "areas": {
                    aid: {
                        "id": a.id or aid,
                        "label": a.label or aid,
                        "coordinator": a.coordinator,
                        "authors": list(a.authors),
                    }
                    for aid, a in sorted(c.email.areas.items())
                },
                # legado: mapa plano generado desde áreas
                "by_author": _by_author_from_areas(c.email.areas) or c.email.coordinators_by_author,
            },
        },
        "traza": {
            "enabled": c.traza.enabled,
            "allow": c.traza.allow,
        },
        "workflow": {
            "master_branch": c.workflow.master_branch,
            "developer_branch": c.workflow.developer_branch,
            "integracion_branch": c.workflow.integracion_branch,
            "ticket_user": c.workflow.ticket_user,
            "integrate_prefix": c.workflow.integrate_prefix,
            "promote_prefix": c.workflow.promote_prefix,
            "version_regex": c.workflow.version_regex,
        },
        "environments": {
            n: {
                "branch": e.branch,
                "base_branch": e.base_branch,
                "prod": e.prod,
                "sandbox": e.sandbox,
                "sandbox_schema": e.sandbox_schema,
                "oracle": asdict(e.oracle),
            }
            for n, e in sorted(c.environments.items())
        },
    }


class Store:
    def __init__(self, path: Path = CONFIG_PATH):
        self.path = path

    def load(self) -> Config:
        if not self.path.is_file():
            src = EXAMPLE_PATH if EXAMPLE_PATH.is_file() else None
            return _from_dict(json.loads(src.read_text(encoding="utf-8"))) if src else Config()
        return _from_dict(json.loads(self.path.read_text(encoding="utf-8")))

    def save(self, cfg: Config) -> None:
        self.path.write_text(json.dumps(_to_dict(cfg), indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

    def edit(self, fn) -> Config:
        cfg = self.load(); fn(cfg); self.save(cfg); return cfg

    def init(self, force: bool = False) -> None:
        if self.path.is_file() and not force:
            raise DeployError(f"Existe {self.path}. Use: config init --force")
        self.save(_from_dict(json.loads(EXAMPLE_PATH.read_text(encoding="utf-8"))) if EXAMPLE_PATH.is_file() else Config())


def _bool(v: str) -> bool:
    return v.lower() in ("1", "true", "yes", "si", "s", "y")


def _email_test(store: Store, to: str = "") -> int:
    """Envía 3 correos de prueba multipart: conflicto, prod OK, prod FAIL."""
    from .notify import (
        NotifyContext, NotifyObject, resolve_recipients, send_notification,
    )

    cfg = store.load()
    em = cfg.email
    if not em.enabled:
        say("ERR", "email.enabled=false. Actívelo en Config / config.json.")
        return 1
    if (em.provider or "smtp").lower() == "smtp" and not em.smtp_host:
        say("ERR", "Falta smtp_host.")
        return 1
    host = (em.smtp_host or "").lower()
    if "smpt." in host:
        say("ERR", f"smtp_host parece typo: {em.smtp_host!r} (¿quiso smtp.gmail.com?)")
        return 1
    if not em.from_addr:
        say("ERR", "Falta email.from.")
        return 1

    author = (to or em.from_addr).strip()
    say("INFO", f"SMTP {em.smtp_host}:{em.smtp_port} tls={em.use_tls} from={em.from_addr}")
    say("INFO", f"Autor de prueba: {author}")

    cases: list[tuple[str, NotifyContext]] = [
        ("A conflicto", NotifyContext(
            kind="conflict",
            ticket="T-TEST",
            source_branch="luis/T-TEST",
            vs_branch="Master",
            commit_author="Luis Perez",
            commit_email=author,
            objects=[
                NotifyObject("sp_factura_mrd", "mrd/sp/sp_factura_mrd.sp", "modificado en ambas ramas"),
                NotifyObject("pkg_util_mrd", "mrd/spb/pkg_util_mrd.spb", "modificado en ambas ramas"),
            ],
        )),
        ("B prod OK", NotifyContext(
            kind="deploy", prod=True, success=True,
            env_name="mrd", ticket="T-TEST", schema="MRD",
            branch="Master", source_label="PR #999 (test)", ref="deadbeef",
            commit_author="Luis Perez", commit_email=author,
            source_branch="luis/T-TEST",
            objects=[
                NotifyObject("sp_factura_mrd", "mrd/sp/sp_factura_mrd.sp", "compilado"),
                NotifyObject("pkg_util_mrd", "mrd/spb/pkg_util_mrd.spb", "compilado"),
            ],
        )),
        ("B prod FAIL", NotifyContext(
            kind="deploy", prod=True, success=False,
            env_name="mrd", ticket="T-TEST", schema="MRD",
            branch="Master", source_label="PR #999 (test)", ref="deadbeef",
            commit_author="Luis Perez", commit_email=author,
            error="ORA-00942: table or view does not exist (test)",
            objects=[NotifyObject("sp_factura_mrd", "mrd/sp/sp_factura_mrd.sp", "falló")],
        )),
        ("C no-prod OK", NotifyContext(
            kind="deploy", prod=False, success=True,
            env_name="mrdd", ticket="T-TEST", schema="MRD",
            branch="Developer", source_label="PR #998 (test)", ref="cafebabe",
            commit_author="Luis Perez", commit_email=author,
            objects=[NotifyObject("sp_demo", "mrd/sp/sp_demo.sp", "compilado")],
        )),
    ]

    failed = 0
    for label, ctx in cases:
        recips = resolve_recipients(cfg, ctx)
        say("INFO", f"{label} → {', '.join(recips) or '(nadie)'}")
        if ctx.kind == "conflict":
            # solo autor
            if {_norm_email(r) for r in recips} != {_norm_email(author)}:
                say("ERR", f"{label}: conflicto debe ser solo autor={author}, got={recips}")
                failed += 1
                continue
        if ctx.kind == "deploy" and ctx.prod:
            if author not in recips:
                say("ERR", f"{label}: falta el autor en prod")
                failed += 1
                continue
            # avisar si hay coordinadores de área distintos del autor
            extras = [r for r in recips if r != author]
            if extras:
                say("INFO", f"{label}: también reciben (gerente/coord): {', '.join(extras)}")
        if ctx.kind == "deploy" and not ctx.prod:
            # no-prod: autor + always; no coord de área (salvo que sea el mismo always/autor)
            always = {_norm_email(a) for a in cfg.email.coordinators_always}
            always.add(_norm_email(author))
            area_leaks = []
            for area in cfg.email.areas.values():
                c = (area.coordinator or "").strip()
                if c and _norm_email(c) not in always and any(
                    _norm_email(c) == _norm_email(r) for r in recips
                ):
                    area_leaks.append(c)
            if area_leaks:
                say("ERR", f"{label}: no-prod no debe ir a coord de área: {area_leaks}")
                failed += 1
                continue
        ok = send_notification(cfg, ctx)
        if ok:
            say("OK", f"{label} enviado")
        else:
            say("ERR", f"{label} falló")
            failed += 1

    if failed:
        say("ERR", f"{failed} caso(s) fallaron")
        return 1
    say("OK", "email-test completo — revise bandejas (autor y coordinador)")
    say("INFO", "Conflicto → solo autor. Prod → autor + always + coord de área. No-prod → sin coord de área.")
    return 0


def _norm_email(value: str) -> str:
    return (value or "").strip().lower()


def run_config_cli(store: Store, argv: list[str]) -> int:
    """Subcomandos: show | init | set | env | pr."""
    p = argparse.ArgumentParser(prog="config")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("show")
    i = sub.add_parser("init"); i.add_argument("--force", action="store_true")
    s = sub.add_parser("set"); s.add_argument("key"); s.add_argument("value")
    e = sub.add_parser("env"); es = e.add_subparsers(dest="ecmd", required=True)
    es.add_parser("list")
    a = es.add_parser("add"); a.add_argument("name"); a.add_argument("--branch", required=True); a.add_argument("--base-branch", default="")
    r = es.add_parser("remove"); r.add_argument("name")
    b = es.add_parser("set-branch"); b.add_argument("name"); b.add_argument("--branch", required=True); b.add_argument("--base-branch", default="")
    o = es.add_parser("oracle"); o.add_argument("name"); o.add_argument("--dsn", required=True); o.add_argument("--user", required=True); o.add_argument("--password", required=True); o.add_argument("--schema", default="")
    pr = sub.add_parser("pr"); pr.add_argument("--provider", required=True); pr.add_argument("--remote", default="origin")
    et = sub.add_parser("email-test", help="Enviar correos de prueba (conflicto + prod OK + prod FAIL)")
    et.add_argument("--to", default="", help="Forzar destinatario autor (default: email.from)")
    args = p.parse_args(argv)

    try:
        if args.cmd == "email-test":
            return _email_test(store, args.to)
        if args.cmd == "show":
            c = store.load()
            print(f"Archivo: {store.path}\nrepo: {c.repo_path}\npr: {c.pr_provider}/{c.pr_remote}")
            if c.email.provider == "http":
                print(f"email: {'on' if c.email.enabled else 'off'} provider=http endpoint={c.email.endpoint or '-'} from={c.email.from_addr or '-'}")
            else:
                print(f"email: {'on' if c.email.enabled else 'off'} provider=smtp smtp={c.email.smtp_host or '-'} from={c.email.from_addr or '-'}")
            tz = "off" if not c.traza.enabled else ("allow" if c.traza.allow else "block")
            print(f"traza_check={tz}")
            w = c.workflow
            print(f"workflow: master={w.master_branch} developer={w.developer_branch} "
                  f"integracion={w.integracion_branch} "
                  f"prefixes={w.integrate_prefix}|{w.promote_prefix}")
            print(f"stop_on_error={c.stop_on_error} fetch={c.fetch_on_checkout} dry_run={c.dry_run}")
            for n, e in sorted(c.environments.items()):
                sch = f" schema={e.oracle.schema}" if e.oracle.schema else ""
                usr = e.oracle.user or "(prompt)"
                prod = " PROD" if e.prod else ""
                print(f"  {n}: {e.branch} (base {e.base_branch}){prod} oracle={usr}@{e.oracle.dsn}{sch} pwd={mask(e.oracle.password)}")
            return 0
        if args.cmd == "init":
            store.init(args.force); say("OK", f"Creado {store.path}"); return 0
        if args.cmd == "set":
            def m(c):
                k, v = args.key, args.value
                if k == "repo_path": c.repo_path = v
                elif k == "stop_on_error": c.stop_on_error = _bool(v)
                elif k == "fetch_on_checkout": c.fetch_on_checkout = _bool(v)
                elif k == "dry_run": c.dry_run = _bool(v)
                else: raise DeployError(f"Clave desconocida: {k}")
            store.edit(m); say("OK", f"{args.key} actualizado"); return 0
        if args.cmd == "env":
            n = getattr(args, "name", "").lower()
            if args.ecmd == "list":
                for k, e in sorted(store.load().environments.items()):
                    print(f"{k}: {e.branch}")
                return 0
            if args.ecmd == "add":
                store.edit(lambda c: c.environments.setdefault(args.name.lower(), Environment(args.branch, args.base_branch or args.branch)))
                say("OK", f"Ambiente {args.name} agregado"); return 0
            if args.ecmd == "remove":
                def m(c):
                    if n not in c.environments:
                        raise DeployError(f"No existe {n}")
                    del c.environments[n]
                store.edit(m)
                say("OK", f"Ambiente {n} eliminado"); return 0
            if args.ecmd == "set-branch":
                def m(c):
                    e = c.env(n)
                    e.branch = args.branch
                    e.base_branch = args.base_branch or args.branch
                store.edit(m)
                say("OK", "Ramas actualizadas"); return 0
            if args.ecmd == "oracle":
                store.edit(lambda c: setattr(c.env(n), "oracle", Oracle(args.dsn, args.user, args.password, args.schema)))
                say("OK", f"Oracle de {n} guardado"); return 0
        if args.cmd == "pr":
            store.edit(lambda c: (setattr(c, "pr_provider", args.provider), setattr(c, "pr_remote", args.remote)))
            say("OK", "PR configurado"); return 0
    except DeployError as e:
        say("ERR", str(e)); return 1
    return 0
