"""Menus interactivos (despliegue y configuracion)."""

from config import Config, Environment, Oracle, Store
from core import (ask, ask_secret, clear_screen, confirm, menu, mask, pause, say, say_line,
                  box_title, box_close, box_divider, box_blank, _BOX_W, _C)
from deploy import DeployRequest, run_deploy


def _oracle_form(name: str, cur: Oracle) -> Oracle:
    return Oracle(
        ask(f"DSN [{cur.dsn}]: ", cur.dsn),
        ask(f"Usuario [{cur.user}]: ", cur.user),
        ask_secret("Password (Enter=sin cambio): ") or cur.password,
    )


def _show_banner() -> None:
    """Banner ASCII del tool."""
    cyan = _C['CYAN']
    dim = _C['DIM']
    bold = _C['BOLD']
    end = _C['END']
    print()
    print(f"  {cyan}{bold} ____  _     ____  ____  ____  ____  ____ {end}")
    print(f"  {cyan}{bold}|  _ \\| |   |  _ \\|  _ \\/ ___||  _ \\|  _ \\{end}")
    print(f"  {cyan}{bold}| |_) | |   | |_) | |_) \\___ \\| | | | | | |{end}")
    print(f"  {cyan}{bold}|  __/| |___|  __/|  __/ ___) | |_| | |_| |{end}")
    print(f"  {cyan}{bold}|_|   |_____|_|   |_|   |____/|____/|____/{end}")
    print(f"  {dim}PL/SQL Deploy Tool  ~  by MRD{end}")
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

    mode = menu("Modo", [("run", "Desplegar"), ("dry", "Dry-run")], back=False)
    e = cfg.env(env)
    if not confirm([f"Ambiente: {env}", f"Rama: {e.branch}", f"Fuente: {label}",
                    f"Modo: {'dry-run' if mode == 'dry' else 'deploy'}"]):
        say("INFO", "Cancelado."); return 0

    print()
    try:
        code = run_deploy(cfg, DeployRequest(env, src, pr, commit, mode == "dry"))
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
            say_line("INFO", "PR", cfg.pr_provider)
            print()
            for n, e in sorted(cfg.environments.items()):
                pwd = mask(e.oracle.password)
                say_line("CYAN", n, f"{e.branch} | {e.oracle.user}@{e.oracle.dsn} pwd={pwd}")
            box_close(_BOX_W)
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


def main_menu(store: Store) -> int:
    while True:
        clear_screen()
        _show_banner()
        ch = menu("Menu Principal", [
            ("go",  "Desplegar"),
            ("cfg", "Configuracion"),
            ("exit", "Salir"),
        ], back=False)
        if ch in (None, "exit"):
            say("INFO", "Chau.")
            return 0
        if ch == "go":
            deploy_menu(store)
        elif ch == "cfg":
            config_menu(store)
