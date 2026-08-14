#!/usr/bin/env python3
"""Git Manager: Deployer + Companion (entrada CLI / menú)."""

import argparse
import sys
from pathlib import Path

from .cli import main_menu
from .companion import run_companion_cli
from .config import CONFIG_PATH, Store, run_config_cli
from .core import confirm, confirm_prod, say, setup_terminal
from .deploy import DeployRequest, run_deploy


def main(argv: list[str] | None = None) -> int:
    setup_terminal()
    p = argparse.ArgumentParser(description="Git Manager — Deployer + Companion")
    p.add_argument("--config", default=str(CONFIG_PATH))
    sub = p.add_subparsers(dest="cmd")

    d = sub.add_parser("deploy", help="Desplegar PL/SQL a Oracle (PR o commit)")
    d.add_argument("--env", required=True)
    g = d.add_mutually_exclusive_group(required=True)
    g.add_argument("--pr", type=int)
    g.add_argument("--commit")
    d.add_argument("--dry-run", action="store_true")
    d.add_argument("--dml-only", action="store_true", help="Solo DML (reintento si DDL ya aplicado)")
    d.add_argument("--allow-dirty", action="store_true", help="Permitir working tree sucio")
    d.add_argument("--sandbox", action="store_true", help="Forzar compile en sandbox_schema antes del deploy")
    d.add_argument("--no-sandbox", action="store_true", help="Desactivar sandbox aunque esté en config")
    d.add_argument("--allow-traza", action="store_true",
                   help="Permitir compilar PL/SQL con trazas activas (p_traza, etc.)")
    d.add_argument("-y", action="store_true")

    c = sub.add_parser("config", help="Configuración")
    c.add_argument("args", nargs=argparse.REMAINDER)

    co = sub.add_parser("companion", help="Git Companion (integrate/promote)")
    co.add_argument("args", nargs=argparse.REMAINDER)

    # alias corto
    ad = sub.add_parser("advise", help="Alias de companion")
    ad.add_argument("args", nargs=argparse.REMAINDER)

    sub.add_parser("tui", help="Abrir TUI en terminal (Textual, paneles tipo tmux)")

    args = p.parse_args(argv)
    store = Store(Path(args.config))

    # Primera vez: crear config desde ejemplo
    if not store.path.is_file() and args.cmd is None:
        store.init(); say("INFO", f"Creado {store.path}")

    if args.cmd == "config":
        return run_config_cli(store, args.args or ["show"])

    if args.cmd == "tui":
        from .tui import run_tui
        return run_tui(store)

    if args.cmd in ("companion", "advise"):
        cfg = store.load()
        return run_companion_cli(cfg, args.args or ["-h"])

    if args.cmd == "deploy":
        from .config import require_admin
        cfg = store.load()
        try:
            require_admin(cfg)
        except Exception as e:
            say("ERR", str(e)); return 1
        env = cfg.env(args.env.lower())
        sbx: bool | None = None
        if args.sandbox:
            sbx = True
        elif args.no_sandbox:
            sbx = False
        req = DeployRequest(
            args.env.lower(), "pr" if args.pr else "commit", args.pr, args.commit,
            args.dry_run, args.dml_only, args.allow_dirty, sbx, args.allow_traza,
        )
        if not args.y:
            lbl = f"PR #{args.pr}" if args.pr else f"Commit {args.commit[:12]}"
            modo = "dry-run" if req.dry_run else ("solo DML" if req.dml_only else "deploy")
            lines = [f"Ambiente: {req.env_name}", f"Rama: {env.branch}", f"Fuente: {lbl}", f"Modo: {modo}"]
            if env.prod:
                lines.append("PRODUCCION: si")
            use_sbx = True if sbx is True else (False if sbx is False else env.sandbox)
            if use_sbx:
                lines.append(f"Sandbox: {env.sandbox_schema or '(falta schema)'}")
            if args.allow_traza or cfg.traza.allow:
                lines.append("Allow traza: si")
            if not confirm(lines):
                return 0
            if env.prod and not req.dry_run and not confirm_prod(req.env_name):
                return 0
        try:
            return run_deploy(cfg, req)
        except Exception as e:
            say("ERR", str(e)); return 1

    try:
        return main_menu(store)
    except KeyboardInterrupt:
        say("INFO", "Cancelado."); return 130


if __name__ == "__main__":
    sys.exit(main())
