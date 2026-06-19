#!/usr/bin/env python3
"""Entrada: menú interactivo o CLI (deploy / config)."""

import argparse
import sys
from pathlib import Path

from cli import main_menu
from config import CONFIG_PATH, Store, run_config_cli
from core import confirm, say, setup_terminal
from deploy import DeployRequest, run_deploy


def main(argv: list[str] | None = None) -> int:
    setup_terminal()
    p = argparse.ArgumentParser(description="PL/SQL Deployer")
    p.add_argument("--config", default=str(CONFIG_PATH))
    sub = p.add_subparsers(dest="cmd")

    d = sub.add_parser("deploy")
    d.add_argument("--env", required=True)
    g = d.add_mutually_exclusive_group(required=True)
    g.add_argument("--pr", type=int)
    g.add_argument("--commit")
    d.add_argument("--dry-run", action="store_true")
    d.add_argument("--dml-only", action="store_true", help="Solo DML (reintento si DDL ya aplicado)")
    d.add_argument("-y", action="store_true")

    c = sub.add_parser("config")
    c.add_argument("args", nargs=argparse.REMAINDER)

    args = p.parse_args(argv)
    store = Store(Path(args.config))

    # Primera vez: crear config desde ejemplo
    if not store.path.is_file() and args.cmd is None:
        store.init(); say("INFO", f"Creado {store.path}")

    if args.cmd == "config":
        return run_config_cli(store, args.args or ["show"])

    if args.cmd == "deploy":
        cfg = store.load()
        env = cfg.env(args.env.lower())
        req = DeployRequest(args.env.lower(), "pr" if args.pr else "commit", args.pr, args.commit, args.dry_run, args.dml_only)
        if not args.y:
            lbl = f"PR #{args.pr}" if args.pr else f"Commit {args.commit[:12]}"
            modo = "dry-run" if req.dry_run else ("solo DML" if req.dml_only else "deploy")
            if not confirm([f"Ambiente: {req.env_name}", f"Rama: {env.branch}", f"Fuente: {lbl}",
                            f"Modo: {modo}"]):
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
