"""config.json: carga, guardado y comandos CLI de configuración."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import dataclass, field, asdict
from pathlib import Path

from core import DeployError, OracleConfigError, ask, ask_secret, clear_screen, mask, say

ROOT = Path(__file__).resolve().parent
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
class Environment:
    branch: str = ""; base_branch: str = ""
    oracle: Oracle = field(default_factory=Oracle)

@dataclass
class Config:
    repo_path: str = r"C:\git\rd_tron2000_mrd"
    stop_on_error: bool = True
    fetch_on_checkout: bool = True
    dry_run: bool = False
    pr_provider: str = "auto"  # auto | bitbucket | github
    pr_remote: str = "origin"
    environments: dict[str, Environment] = field(default_factory=dict)

    def env(self, name: str) -> Environment:
        k = name.strip().lower()
        if k not in self.environments:
            raise DeployError(f"Ambiente '{name}' no existe.")
        return self.environments[k]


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
        )
    return Config(
        repo_path=d.get("repo_path", Config.repo_path),
        stop_on_error=d.get("stop_on_error", True),
        fetch_on_checkout=d.get("fetch_on_checkout", True),
        dry_run=d.get("dry_run", False),
        pr_provider=pr.get("provider", "auto"),
        pr_remote=pr.get("remote", "origin"),
        environments=envs,
    )


def _to_dict(c: Config) -> dict:
    """Config → JSON."""
    return {
        "repo_path": c.repo_path,
        "stop_on_error": c.stop_on_error,
        "fetch_on_checkout": c.fetch_on_checkout,
        "dry_run": c.dry_run,
        "pr": {"provider": c.pr_provider, "remote": c.pr_remote},
        "environments": {
            n: {"branch": e.branch, "base_branch": e.base_branch,
                "oracle": asdict(e.oracle)}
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
    args = p.parse_args(argv)

    try:
        if args.cmd == "show":
            c = store.load()
            print(f"Archivo: {store.path}\nrepo: {c.repo_path}\npr: {c.pr_provider}/{c.pr_remote}")
            print(f"stop_on_error={c.stop_on_error} fetch={c.fetch_on_checkout} dry_run={c.dry_run}")
            for n, e in sorted(c.environments.items()):
                sch = f" schema={e.oracle.schema}" if e.oracle.schema else ""
                usr = e.oracle.user or "(prompt)"
                print(f"  {n}: {e.branch} (base {e.base_branch}) oracle={usr}@{e.oracle.dsn}{sch} pwd={mask(e.oracle.password)}")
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
