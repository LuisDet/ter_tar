"""Menus interactivos (despliegue, companion y configuracion)."""

from .companion import run_companion_cli
from .config import Config, Environment, Oracle, Store
from .core import (ask, ask_secret, clear_screen, confirm, confirm_prod, menu, mask, pause,
                  say, say_line, box_title, box_close, box_divider, box_blank, _BOX_W, _C)
from .deploy import DeployRequest, run_deploy


def _oracle_form(name: str, cur: Oracle) -> Oracle:
    return Oracle(
        ask(f"DSN [{cur.dsn}]: ", cur.dsn),
        ask(f"Usuario [{cur.user}]: ", cur.user),
        ask_secret("Password (Enter=sin cambio): ") or cur.password,
        ask(f"Schema [{cur.schema or cur.user or ''}]: ", cur.schema or cur.user or ""),
    )


def _show_banner() -> None:
    """Banner ASCII del tool."""
    cyan = _C['CYAN']
    dim = _C['DIM']
    bold = _C['BOLD']
    end = _C['END']
    print()
    print(f"  {cyan}{bold}  ____ _ _   __  __                                   {end}")
    print(f"  {cyan}{bold} / ___(_) |_|  \\/  | __ _ _ __   __ _  __ _  ___ _ __ {end}")
    print(f"  {cyan}{bold}| |  _| | __| |\\/| |/ _` | '_ \\ / _` |/ _` |/ _ \\ '__|{end}")
    print(f"  {cyan}{bold}| |_| | | |_| |  | | (_| | | | | (_| | (_| |  __/ |   {end}")
    print(f"  {cyan}{bold} \\____|_|\\__|_|  |_|\\__,_|_| |_|\\__,_|\\__, |\\___|_|   {end}")
    print(f"  {cyan}{bold}                                      |___/           {end}")
    print(f"  {dim}Git Manager  ·  Deployer + Companion  ·  MRD{end}")
    print()


def deploy_menu(store: Store) -> int:
    """Asistente: ambiente -> fuente -> modo -> confirmar."""
    clear_screen()
    cfg = store.load()
    if not cfg.environments:
        say("ERR", "Sin ambientes. Menu Configuracion > Ambientes.")
        pause()
        return 1

    env = menu("Ambiente", [(k, f"{k} -> {v.branch}") for k, v in sorted(cfg.environments.items())])
    if not env:
        return 0

    src = menu("Fuente", [("pr", "Pull Request"), ("commit", "Commit")])
    if not src:
        return 0

    pr, commit = None, None
    if src == "pr":
        clear_screen()
        box_title("Pull Request", _BOX_W)
        raw = ask("PR #: ")
        box_close(_BOX_W)
        if not raw.isdigit():
            say("ERR", "PR invalido."); pause(); return 1
        pr, label = int(raw), f"PR #{raw}"
    else:
        clear_screen()
        box_title("Commit", _BOX_W)
        commit = ask("Commit SHA: ")
        box_close(_BOX_W)
        if len(commit) < 7:
            say("ERR", "SHA corto."); pause(); return 1
        label = f"Commit {commit[:12]}"

    mode = menu("Modo", [
        ("run", "Desplegar"),
        ("dry", "Dry-run"),
        ("dml", "Solo DML (DDL ya aplicado)"),
    ], back=False)
    e = cfg.env(env)
    sbx_flag: bool | None = None
    if mode == "run" and e.sandbox_schema:
        sbx_choice = menu("Sandbox", [
            ("cfg", f"Segun config ({'ON' if e.sandbox else 'OFF'} → {e.sandbox_schema})"),
            ("on", f"Usar sandbox {e.sandbox_schema}"),
            ("off", "Sin sandbox"),
        ], back=False)
        sbx_flag = {"on": True, "off": False, "cfg": None}[sbx_choice]
    modo = {"run": "deploy", "dry": "dry-run", "dml": "solo DML"}[mode]
    lines = [f"Ambiente: {env}", f"Rama: {e.branch}", f"Fuente: {label}", f"Modo: {modo}"]
    if e.prod:
        lines.append("PRODUCCION: si")
    allow_traza = False
    if mode != "dml" and cfg.traza.enabled:
        tz = menu("Trazas PL/SQL", [
            ("block", "Bloquear si hay trazas activas (recomendado)"),
            ("allow", "Permitir trazas activas (--allow-traza)"),
        ], back=False)
        allow_traza = tz == "allow" or cfg.traza.allow
    use_sbx = True if sbx_flag is True else (False if sbx_flag is False else e.sandbox)
    if use_sbx and mode == "run":
        lines.append(f"Sandbox: {e.sandbox_schema or '(falta schema)'}")
    if allow_traza:
        lines.append("Allow traza: si")
    if not confirm(lines):
        say("INFO", "Cancelado."); return 0
    if e.prod and mode != "dry" and not confirm_prod(env):
        say("INFO", "Cancelado."); return 0

    print()
    try:
        code = run_deploy(cfg, DeployRequest(
            env, src, pr, commit, mode == "dry", mode == "dml", False, sbx_flag, allow_traza,
        ))
        print()
        if code == 0:
            say("OK", "Despliegue exitoso.")
        else:
            say("WARN", "Despliegue con advertencias.")
    except Exception as ex:
        print()
        say("ERR", str(ex))
        code = 1
    pause()
    return 0  # siempre vuelve al menu principal


def _env_menu(store: Store) -> None:
    while True:
        cfg = store.load()
        opts = [(k, f"{k} -> {v.branch}") for k, v in sorted(cfg.environments.items())]
        opts.append(("add", "Agregar"))
        pick = menu("Ambientes", opts)
        if not pick:
            return
        if pick == "add":
            clear_screen()
            box_title("Nuevo Ambiente", _BOX_W)
            n = ask("Nombre: ").lower()
            br = ask("Rama: ")
            base = ask(f"Base [{br}]: ", br)
            ora = _oracle_form(n, Oracle())
            store.edit(lambda c: c.environments.__setitem__(n, Environment(br, base, ora)))
            box_close(_BOX_W)
            say("OK", f"Ambiente '{n}' creado.")
            pause()
            continue

        act = menu(f"{pick}", [("ora", "Oracle"), ("br", "Ramas"), ("del", "Eliminar")])
        if not act:
            continue
        ev = cfg.environments[pick]
        if act == "ora":
            clear_screen()
            box_title(f"Oracle: {pick}", _BOX_W)
            store.edit(lambda c: setattr(c.environments[pick], "oracle", _oracle_form(pick, ev.oracle)))
            box_close(_BOX_W)
        elif act == "br":
            clear_screen()
            box_title(f"Ramas: {pick}", _BOX_W)
            br = ask(f"Rama [{ev.branch}]: ", ev.branch)
            base = ask(f"Base [{ev.base_branch}]: ", ev.base_branch)
            store.edit(lambda c: (setattr(c.environments[pick], "branch", br),
                                  setattr(c.environments[pick], "base_branch", base)))
            box_close(_BOX_W)
        elif act == "del" and confirm([f"Eliminar '{pick}'"]):
            store.edit(lambda c: c.environments.pop(pick))
        say("OK", "Guardado.")
        pause()


def config_menu(store: Store) -> None:
    while True:
        ch = menu("Configuracion", [
            ("show", "Ver todo"),
            ("user", "ticket_user (Companion)"),
            ("role", "role admin|dev"),
            ("repo", "Ruta repo"),
            ("envs", "Ambientes"),
            ("pr",   "Proveedor PR"),
            ("flags","Opciones"),
            ("init", "Restaurar ejemplo"),
        ])
        if not ch:
            return
        cfg = store.load()
        if ch == "show":
            clear_screen()
            box_title("Configuracion Actual", _BOX_W)
            say_line("INFO", "Repo", cfg.repo_path)
            say_line("INFO", "Role", cfg.role)
            say_line("INFO", "PR", cfg.pr_provider)
            w = cfg.workflow
            say_line("INFO", "Workflow", f"{w.developer_branch} / {w.integracion_branch} / {w.master_branch}")
            say_line("INFO", "ticket_user", w.ticket_user or "(vacío)")
            say_line("INFO", "Prefix legacy", f"{w.integrate_prefix} | {w.promote_prefix}")
            em = cfg.email
            if em.provider == "http":
                say_line("INFO", "Email", f"{'on' if em.enabled else 'off'} | http | {em.endpoint or '-'} | from={em.from_addr or '-'}")
            else:
                say_line("INFO", "Email", f"{'on' if em.enabled else 'off'} | smtp | {em.smtp_host or '-'} | from={em.from_addr or '-'}")
            if em.coordinators_always:
                say_line("INFO", "Coords", ", ".join(em.coordinators_always))
            print()
            for n, e in sorted(cfg.environments.items()):
                pwd = mask(e.oracle.password)
                prod = " PROD" if e.prod else ""
                sbx = f" sbx={e.sandbox_schema}" if e.sandbox_schema else ""
                if e.sandbox:
                    sbx = (sbx or " sbx=?") + ":ON"
                sch = f" schema={e.oracle.schema}" if e.oracle.schema else ""
                say_line("CYAN", n, f"{e.branch}{prod}{sbx} | {e.oracle.user}@{e.oracle.dsn}{sch} pwd={pwd}")
            box_close(_BOX_W)
            pause()
        elif ch == "user":
            clear_screen()
            box_title("ticket_user", _BOX_W)
            u = ask(f"Usuario ramas [{cfg.workflow.ticket_user}]: ", cfg.workflow.ticket_user)
            store.edit(lambda c: setattr(c.workflow, "ticket_user", u.strip()))
            box_close(_BOX_W)
            say("OK", "Guardado.")
            pause()
        elif ch == "role":
            if not cfg.is_admin() and cfg.role != "admin":
                # primer setup: permitir si aún no hay admin explícito en archivo
                pass
            r = menu("Role", [("dev", "dev — solo Companion"), ("admin", "admin — + Deployer")], back=False)
            if r:
                store.edit(lambda c: setattr(c, "role", r))
                say("OK", f"role={r}")
            pause()
        elif ch == "repo":
            clear_screen()
            box_title("Ruta Repo", _BOX_W)
            p = ask(f"Ruta [{cfg.repo_path}]: ", cfg.repo_path)
            store.edit(lambda c: setattr(c, "repo_path", p))
            box_close(_BOX_W)
            say("OK", "Guardado.")
            pause()
        elif ch == "envs":
            if not cfg.is_admin():
                say("ERR", "Ambientes Oracle solo con role=admin."); pause(); continue
            _env_menu(store)
        elif ch == "pr":
            pv = menu("Proveedor PR", [("auto", "Auto"), ("bitbucket", "Bitbucket"), ("github", "GitHub")], back=False)
            clear_screen()
            box_title("Remoto", _BOX_W)
            rm = ask(f"Remoto [{cfg.pr_remote}]: ", cfg.pr_remote)
            store.edit(lambda c: (setattr(c, "pr_provider", pv), setattr(c, "pr_remote", rm)))
            box_close(_BOX_W)
            say("OK", "Guardado.")
            pause()
        elif ch == "flags":
            st = menu("Errores", [("1", "Detener"), ("0", "Continuar")], back=False)
            ft = menu("Fetch", [("1", "Si"), ("0", "No")], back=False)
            store.edit(lambda c: (setattr(c, "stop_on_error", st != "0"),
                                  setattr(c, "fetch_on_checkout", ft != "0")))
            say("OK", "Guardado.")
            pause()
        elif ch == "init" and confirm(["Restaurar config.example.json"]):
            store.init(force=True)
            say("OK", "Restaurado.")
            pause()


def companion_menu(store: Store) -> None:
    """Asistente Companion: ticket + acción."""
    clear_screen()
    box_title("Git Companion", _BOX_W)
    cfg0 = store.load()
    user = cfg0.workflow.ticket_user or "(configure ticket_user)"
    say_line("INFO", "User", user)
    ticket = ask("Ticket clave (ej. PROJ-123): ")
    box_close(_BOX_W)
    if not ticket.strip():
        say("ERR", "Ticket requerido.")
        pause()
        return
    act = menu("Companion", [
        ("start", "start — crear {user}/{ticket} desde Master"),
        ("todev", "to-developer — -dev solo si hay conflicto"),
        ("status", "status — estado del ticket"),
        ("sync", "sync — merge Developer → -dev (dry-run)"),
        ("synca", "sync --apply"),
        ("conflicts", "conflicts — overlap vs Developer"),
        ("version", "version — sugerir versión vs Master"),
        ("ready", "ready-master (rebase dry-run)"),
        ("readya", "ready-master --apply"),
        ("notify", "notify-owners"),
        ("track", "track — ledger Git + Oracle"),
        ("clean", "cleanup (dry-run)"),
    ])
    if not act:
        return
    cfg = store.load()
    mapping = {
        "start": ["start", "--ticket", ticket, "-y"],
        "todev": ["to-developer", "--ticket", ticket, "-y"],
        "status": ["status", "--ticket", ticket],
        "sync": ["sync", "--ticket", ticket],
        "synca": ["sync", "--ticket", ticket, "--apply", "-y"],
        "conflicts": ["conflicts", "--ticket", ticket, "--vs", "developer"],
        "version": ["version", "--ticket", ticket],
        "ready": ["ready-master", "--ticket", ticket],
        "readya": ["ready-master", "--ticket", ticket, "--apply", "-y"],
        "notify": ["notify-owners", "--ticket", ticket],
        "track": ["track", "--ticket", ticket, "--refresh"],
        "clean": ["cleanup", "--ticket", ticket],
    }
    print()
    try:
        run_companion_cli(cfg, mapping[act])
    except Exception as ex:
        say("ERR", str(ex))
    pause()


def main_menu(store: Store) -> int:
    while True:
        clear_screen()
        _show_banner()
        ch = menu("Menu Principal", [
            ("tui", "TUI terminal (paneles)"),
            ("go",  "Deployer — Desplegar (admin)"),
            ("comp", "Companion — feature / -dev"),
            ("cfg", "Configuracion"),
            ("exit", "Salir"),
        ], back=False)
        if ch in (None, "exit"):
            say("INFO", "Chau.")
            return 0
        if ch == "tui":
            from .tui import run_tui
            return run_tui(store)
        if ch == "go":
            from .config import require_admin
            try:
                require_admin(store.load())
            except Exception as e:
                say("ERR", str(e)); pause(); continue
            deploy_menu(store)
        elif ch == "comp":
            companion_menu(store)
        elif ch == "cfg":
            config_menu(store)
