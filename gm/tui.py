"""TUI Textual para Git Manager — inspirada en Posting + Bagels.

Uso:
  python main.py tui

Diseño: theme soft-rose, paneles Bagels (border: round), botones sin caja,
más padding/gutter. Colores vía $primary/$accent.
"""

from __future__ import annotations

import asyncio
import os
import sys
import threading
from datetime import datetime
from typing import Callable

from textual import on
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.theme import Theme
from textual.widgets import (Button, Checkbox, Footer, Header, Input, Label,
                             RichLog, Rule, Select, Static, TabbedContent, TabPane)

from .companion import run_companion_cli
from .config import EmailArea, Environment, Oracle, Store, _by_author_from_areas, _slug_area
from .core import set_ui_hooks
from .deploy import DeployRequest, run_deploy


def _fl(text: str) -> Static:
    """Etiqueta persistente encima de un campo (placeholder no alcanza)."""
    return Static(text, classes="field-label")

# Theme al estilo Posting (YAML → Theme): primary/accent + surface/panel
# ansi=True → rojo visible en consolas Windows sin truecolor
SOFT_ROSE = Theme(
    name="soft-rose",
    primary="#b84a4a",       # rojo suave (branding)
    secondary="#8a6a6a",
    accent="#d06060",        # foco / títulos
    warning="#d4a574",
    error="#d06060",
    success="#6aaa6a",
    background="#121010",
    surface="#1a1616",
    panel="#221c1c",
    foreground="#efe8e8",
    dark=True,
    ansi=False,
)


def _enable_windows_color() -> None:
    os.environ.setdefault("FORCE_COLOR", "1")
    os.environ.setdefault("COLORTERM", "truecolor")
    if sys.platform != "win32":
        return
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.GetStdHandle(-11)
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)
    except Exception:
        pass
    try:
        os.system("")
    except Exception:
        pass


class ConfirmModal(ModalScreen[bool]):
    CSS = """
    ConfirmModal { align: center middle; background: $background 60%; }
    #confirm-box {
        width: 62; height: auto; max-height: 20;
        background: $surface;
        border: round $accent;
        padding: 1 2;
    }
    #confirm-title { color: $accent; text-style: bold; margin-bottom: 1; }
    #confirm-body { color: $foreground; margin-bottom: 1; }
    #confirm-btns { height: 3; align: center middle; }
    #confirm-btns Button { margin: 0 1; min-width: 12; width: auto; border: none; }
    """

    def __init__(self, title: str, body: str) -> None:
        super().__init__()
        self._title = title
        self._body = body

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-box"):
            yield Label(self._title, id="confirm-title")
            yield Static(self._body, id="confirm-body")
            with Horizontal(id="confirm-btns"):
                yield Button("Sí", variant="primary", id="yes")
                yield Button("No", id="no")

    @on(Button.Pressed, "#yes")
    def yes(self) -> None:
        self.dismiss(True)

    @on(Button.Pressed, "#no")
    def no(self) -> None:
        self.dismiss(False)

    def on_key(self, event) -> None:
        if event.key in ("y", "s", "enter"):
            self.dismiss(True)
        elif event.key in ("n", "escape"):
            self.dismiss(False)


class PromptModal(ModalScreen[str | None]):
    CSS = """
    PromptModal { align: center middle; background: $background 60%; }
    #prompt-box {
        width: 62; height: auto;
        background: $surface;
        border: wide $error;
        padding: 1 2;
    }
    #prompt-title { color: $error; text-style: bold; }
    #prompt-hint { color: $foreground-muted; margin: 1 0; }
    #prompt-in { margin-bottom: 1; border: none; }
    #confirm-btns { height: 3; align: center middle; }
    #confirm-btns Button { margin: 0 1; min-width: 12; width: auto; border: none; }
    """

    def __init__(self, title: str, hint: str, *, password: bool = False) -> None:
        super().__init__()
        self._title = title
        self._hint = hint
        self._password = password

    def compose(self) -> ComposeResult:
        with Vertical(id="prompt-box"):
            yield Label(self._title, id="prompt-title")
            yield Static(self._hint, id="prompt-hint")
            yield Input(
                placeholder="escriba aquí…",
                id="prompt-in",
                password=self._password,
            )
            with Horizontal(id="confirm-btns"):
                yield Button("OK", variant="error", id="ok")
                yield Button("Cancelar", id="cancel")

    @on(Button.Pressed, "#ok")
    def ok(self) -> None:
        self.dismiss(self.query_one("#prompt-in", Input).value)

    @on(Button.Pressed, "#cancel")
    def cancel(self) -> None:
        self.dismiss(None)

    @on(Input.Submitted, "#prompt-in")
    def submitted(self) -> None:
        self.dismiss(self.query_one("#prompt-in", Input).value)


class GitManagerTui(App[int]):
    """Layout tipo Posting: sidebar surface + workspace panel + log."""

    TITLE = "Git Manager"
    SUB_TITLE = "Deployer · Companion"
    # Bagels: border round / botones sin caja / más padding
    CSS = """
    Screen { background: $background; color: $foreground; }

    Header {
        background: $surface;
        color: $accent;
        text-style: bold;
        dock: top;
    }
    Footer { background: $surface; color: $foreground-muted; }

    #topbar {
        height: auto;
        background: $surface;
        padding: 1 2 2 2;
        margin-bottom: 1;
    }
    #brand { color: $accent; text-style: bold; height: 1; }
    #tagline { color: $foreground-muted; height: 1; margin-top: 1; }
    #meta { color: $secondary; height: 1; margin-top: 1; }

    #body { height: 1fr; padding: 0 2 1 2; }

    #sidebar {
        width: 46;
        min-width: 40;
        background: $surface;
        border: round $panel-lighten-2;
        margin-right: 2;
        padding: 1 2 2 2;
    }
    #sidebar:focus-within { border: round $accent; }
    #sidebar-title {
        color: $accent;
        text-style: bold;
        height: 1;
        margin-bottom: 2;
    }

    #main-col {
        width: 1fr;
        background: $surface;
        border: round $panel-lighten-2;
        padding: 1 2 2 2;
    }
    #main-col:focus-within { border: round $accent; }
    #log-title {
        color: $accent;
        text-style: bold;
        height: 1;
        margin-bottom: 2;
    }
    #log {
        height: 1fr;
        background: $background;
        border: none;
        padding: 1;
        margin: 1 0 2 0;
        scrollbar-color: $accent 55%;
        scrollbar-background: $surface;
    }
    #status-bar { height: 1; color: $foreground-muted; margin-top: 1; }

    TabbedContent { height: 1fr; background: $surface; }
    Tabs { background: $surface; dock: top; margin-bottom: 2; }
    Tab { color: $foreground-muted; background: $surface; padding: 0 2; }
    Tab.-active {
        color: $foreground;
        background: $primary;
        text-style: bold;
    }
    Underline > .underline--bar { color: $accent; background: $accent; }
    ContentSwitcher { height: 1fr; background: $surface; }
    TabPane { padding: 1 0 0 0; background: $surface; }

    .section {
        color: $accent;
        text-style: bold;
        margin: 2 0 1 0;
        height: auto;
        padding: 0;
    }
    .field-label {
        color: $foreground;
        height: auto;
        margin: 1 0 0 0;
    }
    .hint { color: $foreground-muted; margin: 0 0 2 0; height: auto; }
    .hidden { display: none; }
    /* Verticals toggled show/hide must grow with their Inputs (else height≈1). */
    .cfg-block {
        height: auto;
        width: 100%;
        layout: vertical;
    }
    Rule { margin: 2 0; color: $panel; height: 1; }

    /* Misma caja que los botones: padding 1 2, min-height 3 */
    Input {
        background: $background;
        border: none;
        padding: 1 2;
        height: auto;
        min-height: 3;
        margin: 0 0 1 0;
        color: $foreground;
        content-align: left middle;
    }
    Input:focus {
        background: $surface-lighten-1;
        border-left: outer $accent;
        padding: 1 2 1 1;
    }

    Select {
        background: transparent;
        border: none;
        margin: 0 0 1 0;
        color: $foreground;
        height: auto;
        padding: 0;
    }
    SelectCurrent {
        background: $background;
        border: none;
        height: auto;
        min-height: 3;
        padding: 1 2;
        content-align: left middle;
    }
    Select:focus > SelectCurrent {
        background: $surface-lighten-1;
        border-left: outer $accent;
        padding: 1 2 1 1;
    }
    SelectOverlay {
        background: $panel;
        border: round $accent;
        padding: 0 1;
    }
    SelectOverlay > OptionList { background: $panel; border: none; }
    OptionList > .option-list--option-highlighted {
        background: $primary;
        color: $foreground;
        text-style: bold;
    }

    Checkbox {
        background: $surface;
        color: $foreground;
        border: none;
        margin: 0 0 1 0;
        padding: 0 1;
        height: 2;
    }
    Checkbox:focus > .toggle--button { background: $accent; }

    Button {
        width: 100%;
        height: auto;
        min-height: 3;
        margin: 0;
        padding: 1 2;
        background: transparent;
        color: $accent 70%;
        border: none;
        text-style: none;
        min-width: 0;
        content-align: center middle;
    }
    Button:hover { background: $panel-darken-2; color: $accent; }
    Button:focus { background: $accent 15%; color: $accent; text-style: bold; }
    Button.-primary {
        background: $surface;
        color: $accent;
        text-style: bold;
        border: none;
    }
    Button.-primary:hover { background: $primary 40%; color: $foreground; }
    Button.-warning { background: transparent; color: $warning; border: none; }
    Button.-warning:hover { background: $warning 15%; color: $warning; }
    Button.-success {
        background: $surface;
        color: $success;
        text-style: bold;
        border: none;
    }
    Button.-success:hover { background: $success 20%; }
    Button.-error { background: transparent; color: $error; border: none; }

    .btn-grid {
        layout: grid;
        grid-size: 2;
        grid-gutter: 1 2;
        height: auto;
        margin: 0 0 2 0;
    }
    .btn-grid Button {
        width: 100%;
        height: auto;
        min-height: 3;
        margin: 0;
        padding: 1 2;
        content-align: center middle;
    }

    #flow-box {
        background: transparent;
        border: none;
        padding: 1 0 2 0;
        margin: 0;
        height: auto;
        color: $foreground-muted;
    }
    #c-notify { margin: 1 0 2 0; height: 3; }
    #deploy { margin-top: 2; height: 3; }
    """

    BINDINGS = [
        Binding("q", "quit", "Salir", show=True),
        Binding("ctrl+l", "clear_log", "Limpiar", show=True),
        Binding("s", "do_status", "Status", show=True),
        Binding("ctrl+p", "command_palette", "Palette", show=True),
        Binding("question_mark", "help_msg", "Ayuda"),
    ]

    def __init__(self, store: Store) -> None:
        super().__init__()
        self.store = store
        self._busy = False
        self.exit_code = 0
        # ponytail: track selected env so switch can persist the form first
        self._cfg_env_focus = ""
        self._cfg_area_focus = ""
        self._filling_env = False
        self._filling_area = False

    def compose(self) -> ComposeResult:
        cfg = self.store.load()
        envs = [(e, e) for e in sorted(cfg.environments.keys())] or [("mrdd", "mrdd")]
        w = cfg.workflow

        yield Header(show_clock=True)

        with Vertical(id="topbar"):
            yield Static("GIT MANAGER", id="brand")
            yield Static(
                "Companion · Config · Deployer(admin)    ·    Master = verdad",
                id="tagline",
            )
            yield Static(self._meta_line(cfg), id="meta")

        with Horizontal(id="body"):
            with Vertical(id="sidebar"):
                yield Static("CONTROLES", id="sidebar-title")
                with TabbedContent(initial="tab-companion"):
                    with TabPane("Companion", id="tab-companion"):
                        with VerticalScroll():
                            yield Static("Ticket (clave)", classes="section")
                            yield Input(value="", id="ticket", placeholder="PROJ-123")
                            yield Static(
                                f"user={w.ticket_user or '?'} → {{user}}/{{ticket}}  |  sandbox {{user}}/{{ticket}}-dev",
                                classes="hint",
                            )
                            yield Static(id="flow-box")
                            yield Rule()
                            yield Static("Acciones", classes="section")
                            with Container(classes="btn-grid"):
                                yield Button("Start", id="c-start", variant="primary")
                                yield Button("Status", id="c-status")
                                yield Button("To Developer", id="c-todev")
                                yield Button("Sync dry", id="c-sync")
                                yield Button("Sync APPLY", id="c-sync-apply", variant="warning")
                                yield Button("Conflicts", id="c-conflicts")
                                yield Button("Version", id="c-version")
                                yield Button("Ready dry", id="c-prep")
                                yield Button("Ready APPLY", id="c-prep-apply", variant="warning")
                                yield Button("Track", id="c-track")
                                yield Button("Cleanup", id="c-cleanup")
                            yield Button("Notify owners", id="c-notify", classes="notify-btn")
                            yield Rule()
                            yield Static("Conflicts vs", classes="section")
                            yield Select(
                                [
                                    ("Developer", "developer"),
                                    ("Integración", "integracion"),
                                    ("Master", "master"),
                                ],
                                value="developer",
                                id="vs-select",
                                allow_blank=False,
                            )

                    with TabPane("Config", id="tab-config"):
                        with VerticalScroll():
                            yield Static("Companion", classes="section")
                            yield _fl("Usuario de ramas  (prefijo: usuario/ticket)")
                            yield Input(
                                value=w.ticket_user or "",
                                id="cfg-ticket-user",
                                placeholder="ej. luis",
                            )
                            yield _fl("Rama Master")
                            yield Input(value=w.master_branch, id="cfg-master", placeholder="Master")
                            yield _fl("Rama Developer")
                            yield Input(value=w.developer_branch, id="cfg-developer", placeholder="Developer")
                            yield _fl("Rama Integración")
                            yield Input(
                                value=w.integracion_branch, id="cfg-integracion",
                                placeholder="Integracion",
                            )
                            if cfg.is_admin():
                                yield Rule()
                                yield Static("Repo Git", classes="section")
                                yield _fl("Carpeta del repositorio SQL")
                                yield Input(
                                    value=cfg.repo_path, id="cfg-repo",
                                    placeholder=r"C:\git\rd_tron2000_mrd",
                                )

                                yield Static("Pull requests", classes="section")
                                yield Static(
                                    "Usuario/token API solo si el proveedor lo exige "
                                    "(Bitbucket/GitHub). Sin eso, el deploy usa refs Git locales.",
                                    classes="hint",
                                )
                                yield _fl("Proveedor")
                                yield Select(
                                    [("auto", "auto"), ("bitbucket", "bitbucket"), ("github", "github")],
                                    value=cfg.pr_provider if cfg.pr_provider in ("auto", "bitbucket", "github") else "auto",
                                    id="cfg-pr-provider",
                                    allow_blank=False,
                                )
                                yield _fl("Remoto Git  (origin, etc.)")
                                yield Input(value=cfg.pr_remote, id="cfg-pr-remote", placeholder="origin")
                                _pr_auth = bool(cfg.pr_api_user or cfg.pr_api_token)
                                yield Checkbox(
                                    "Configurar usuario/token API",
                                    value=_pr_auth,
                                    id="cfg-pr-auth",
                                )
                                with Vertical(id="cfg-pr-auth-block", classes="cfg-block" + ("" if _pr_auth else " hidden")):
                                    yield _fl("Usuario API")
                                    yield Input(value=cfg.pr_api_user, id="cfg-pr-user", placeholder="usuario")
                                    yield _fl("Token / contraseña API")
                                    yield Input(
                                        value=cfg.pr_api_token, id="cfg-pr-token",
                                        placeholder="token", password=True,
                                    )

                                yield Static("Opciones de deploy", classes="section")
                                yield Checkbox("Parar si hay error", value=cfg.stop_on_error, id="cfg-stop-on-error")
                                yield Checkbox(
                                    "Fetch al cambiar de rama  (git fetch antes del checkout)",
                                    value=cfg.fetch_on_checkout, id="cfg-fetch",
                                )
                                yield Checkbox("Dry-run por defecto", value=cfg.dry_run, id="cfg-dry-default")
                                yield _fl("Trazas PL/SQL (dbg / put_line de depuración)")
                                yield Static(
                                    "Una sola regla: no escanear · bloquear el deploy · o avisar y seguir.",
                                    classes="hint",
                                )
                                _tz = (
                                    "off" if not cfg.traza.enabled
                                    else ("allow" if cfg.traza.allow else "block")
                                )
                                yield Select(
                                    [
                                        ("No escanear", "off"),
                                        ("Bloquear si hay traza", "block"),
                                        ("Avisar y continuar", "allow"),
                                    ],
                                    value=_tz if _tz in ("off", "block", "allow") else "block",
                                    id="cfg-traza-mode",
                                    allow_blank=False,
                                )

                                yield Static("Ambientes Oracle", classes="section")
                                yield Static(
                                    "Un ambiente = un destino de deploy (mrdd, prod…). "
                                    "No es una rama Git: la rama es un dato del ambiente.",
                                    classes="hint",
                                )
                                env_opts = [(e, e) for e in sorted(cfg.environments.keys())] or [("mrdd", "mrdd")]
                                env0 = env_opts[0][1]
                                yield _fl("1 · Ambiente que estás editando")
                                yield Select(env_opts, value=env0, id="cfg-env", allow_blank=False)

                                yield Static("2 · Datos del ambiente", classes="section")
                                yield Static(
                                    f"Editando «{env0}». Cambiar el desplegable guarda "
                                    f"estos campos en el ambiente anterior.",
                                    id="cfg-env-caption",
                                    classes="hint",
                                )
                                ev = cfg.environments.get(env0) or Environment()
                                yield _fl("Rama Git de este ambiente")
                                yield Input(value=ev.branch, id="cfg-env-branch", placeholder="Developer")
                                yield _fl("Rama base de las PRs")
                                yield Input(value=ev.base_branch, id="cfg-env-base", placeholder="Developer")
                                yield Checkbox("Es producción (pide confirmación extra)", value=ev.prod, id="cfg-env-prod")
                                yield Checkbox("Compilar primero en sandbox", value=ev.sandbox, id="cfg-env-sandbox")
                                with Vertical(id="cfg-sbx-block", classes="cfg-block" + ("" if ev.sandbox else " hidden")):
                                    yield _fl("Esquema sandbox  (MRD_SBX, etc.)")
                                    yield Input(
                                        value=ev.sandbox_schema, id="cfg-env-sbx",
                                        placeholder="MRD_SBX",
                                    )
                                yield _fl("Conexión Oracle  (host:puerto/servicio)")
                                yield Input(value=ev.oracle.dsn, id="cfg-ora-dsn", placeholder="localhost:1521/XEPDB1")
                                yield _fl("Usuario Oracle  (vacío = pedir al desplegar)")
                                yield Input(value=ev.oracle.user, id="cfg-ora-user", placeholder="usuario")
                                yield _fl("Contraseña Oracle  (vacía = pedir al desplegar)")
                                yield Input(
                                    value=ev.oracle.password, id="cfg-ora-password",
                                    placeholder="dejar vacío para pedirla al deploy", password=True,
                                )
                                yield _fl("Esquema dueño de objetos  (MRD, etc.)")
                                yield Input(value=ev.oracle.schema, id="cfg-ora-schema", placeholder="MRD")
                                with Container(classes="btn-grid"):
                                    yield Button("Guardar estos datos", id="cfg-env-save", variant="primary")
                                    yield Button("Quitar de la lista", id="cfg-env-del", variant="warning")

                                yield Static("3 · Añadir ambiente", classes="section")
                                yield Static(
                                    "Duplica lo de arriba con otro nombre (queda guardado al crear).",
                                    classes="hint",
                                )
                                yield _fl("Nombre nuevo")
                                yield Input(placeholder="ej. mrdd", id="cfg-env-new")
                                yield Button("Crear ambiente", id="cfg-env-add")

                                yield Static("Email de avisos", classes="section")
                                yield Static(
                                    "SMTP = servidor de correo. HTTP = endpoint API que envía el mail. "
                                    "Usuario/contraseña y token son opcionales.",
                                    classes="hint",
                                )
                                yield Checkbox("Enviar correo al desplegar", value=cfg.email.enabled, id="cfg-email-enabled")
                                yield _fl("Cómo se envía")
                                yield Select(
                                    [("SMTP", "smtp"), ("HTTP", "http")],
                                    value=cfg.email.provider if cfg.email.provider in ("smtp", "http") else "smtp",
                                    id="cfg-email-provider",
                                    allow_blank=False,
                                )
                                yield _fl("Remitente (from)")
                                yield Input(
                                    value=cfg.email.from_addr, id="cfg-email-from",
                                    placeholder="deploy@empresa.com",
                                )
                                _smtp = cfg.email.provider != "http"
                                _email_auth = bool(cfg.email.user or cfg.email.password)
                                _http_tok = bool(cfg.email.api_token)
                                with Vertical(id="cfg-smtp-block", classes="cfg-block" + ("" if _smtp else " hidden")):
                                    yield Static(
                                        "Relay interno (IP + puerto 25, sin login): "
                                        "deja usuario/contraseña apagado y desactiva TLS.",
                                        classes="hint",
                                    )
                                    yield _fl("Servidor SMTP  (IP o hostname)")
                                    yield Input(value=cfg.email.smtp_host, id="cfg-email-host", placeholder="10.0.0.25")
                                    yield _fl("Puerto SMTP  (25 interno · 587 con auth)")
                                    yield Input(
                                        value=str(cfg.email.smtp_port), id="cfg-email-port", placeholder="25",
                                    )
                                    yield Checkbox(
                                        "Usar TLS / STARTTLS  (off en relay interno puerto 25)",
                                        value=cfg.email.use_tls,
                                        id="cfg-email-tls",
                                    )
                                    yield Checkbox(
                                        "Configurar usuario y contraseña SMTP",
                                        value=_email_auth,
                                        id="cfg-email-auth",
                                    )
                                    with Vertical(
                                        id="cfg-email-auth-block",
                                        classes="cfg-block" + ("" if _email_auth else " hidden"),
                                    ):
                                        yield _fl("Usuario SMTP")
                                        yield Input(
                                            value=cfg.email.user, id="cfg-email-user",
                                            placeholder="usuario smtp",
                                        )
                                        yield _fl("Contraseña SMTP")
                                        yield Input(
                                            value=cfg.email.password, id="cfg-email-password",
                                            placeholder="contraseña smtp", password=True,
                                        )
                                with Vertical(id="cfg-http-block", classes="cfg-block" + ("" if not _smtp else " hidden")):
                                    yield _fl("Endpoint HTTP")
                                    yield Input(
                                        value=cfg.email.endpoint, id="cfg-email-endpoint",
                                        placeholder="https://…/v1/send",
                                    )
                                    yield Checkbox(
                                        "Configurar token HTTP",
                                        value=_http_tok,
                                        id="cfg-email-http-auth",
                                    )
                                    with Vertical(
                                        id="cfg-email-http-auth-block",
                                        classes="cfg-block" + ("" if _http_tok else " hidden"),
                                    ):
                                        yield _fl("Token HTTP")
                                        yield Input(
                                            value=cfg.email.api_token, id="cfg-email-token",
                                            placeholder="token", password=True,
                                        )

                                yield Static("Destinatarios del correo", classes="section")
                                yield Static(
                                    "Owner = autor del PR/commit (siempre). "
                                    "Gerente = siempre en copia. "
                                    "Área = coordinador + autores de ese equipo.",
                                    classes="hint",
                                )
                                yield _fl("Gerentes / siempre en copia  (emails separados por coma)")
                                yield Input(
                                    value=", ".join(cfg.email.coordinators_always),
                                    id="cfg-email-always",
                                    placeholder="gerente@empresa.com, director@empresa.com",
                                )
                                _areas = cfg.email.areas
                                _area_opts = [
                                    (f"{a.label or aid} ({aid})", aid)
                                    for aid, a in sorted(_areas.items())
                                ] or [("— sin áreas —", "_none_")]
                                _area0 = _area_opts[0][1]
                                yield _fl("1 · Área a editar")
                                yield Select(_area_opts, value=_area0, id="cfg-area", allow_blank=False)
                                yield Static(
                                    f"Editando área «{_area0}»",
                                    id="cfg-area-caption",
                                    classes="hint",
                                )
                                _ar = _areas.get(_area0) or EmailArea()
                                yield _fl("Nombre del área  (Base de datos, Web…)")
                                yield Input(value=_ar.label, id="cfg-area-label", placeholder="Base de datos")
                                yield _fl("Email del coordinador de esta área")
                                yield Input(
                                    value=_ar.coordinator, id="cfg-area-coord",
                                    placeholder="coord-bdd@empresa.com",
                                )
                                yield _fl("Autores del área  (login o email, separados por coma)")
                                yield Input(
                                    value=", ".join(_ar.authors),
                                    id="cfg-area-authors",
                                    placeholder="jperez, luis, maria@empresa.com",
                                )
                                with Container(classes="btn-grid"):
                                    yield Button("Guardar esta área", id="cfg-area-save", variant="primary")
                                    yield Button("Quitar área", id="cfg-area-del", variant="warning")
                                yield Static("2 · Añadir área", classes="section")
                                yield _fl("Id corto del área nueva  (bdd, web, data…)")
                                yield Input(placeholder="ej. bdd", id="cfg-area-new")
                                yield Button("Crear área", id="cfg-area-add")

                            yield Button("Guardar todo", id="cfg-save", variant="primary")
                            yield Button("Recargar", id="cfg-reload")

                    if cfg.is_admin():
                        with TabPane("Deployer", id="tab-deploy"):
                            with VerticalScroll():
                                yield Static("Ambiente", classes="section")
                                yield Select(envs, value=envs[0][1], id="env-select", allow_blank=False)
                                yield Static("Fuente", classes="section")
                                yield Select(
                                    [("Pull Request", "pr"), ("Commit SHA", "commit")],
                                    value="pr", id="src-select", allow_blank=False,
                                )
                                yield Input(placeholder="PR #  o  commit SHA", id="ref")
                                yield Rule()
                                yield Static("Opciones", classes="section")
                                yield Checkbox("Dry-run (recomendado)", value=True, id="dry")
                                yield Checkbox("Solo DML", id="dml")
                                yield Checkbox("Allow dirty", id="dirty")
                                yield Checkbox("Allow traza", id="traza")
                                yield Button("Desplegar", id="deploy", variant="success")

            with Vertical(id="main-col"):
                yield Static("SALIDA", id="log-title")
                yield RichLog(id="log", highlight=True, markup=True, wrap=True, max_lines=2000)
                yield Static("Listo", id="status-bar")

        yield Footer()

    def on_mount(self) -> None:
        self.register_theme(SOFT_ROSE)
        self.theme = "soft-rose"
        cfg = self.store.load()
        w = cfg.workflow
        user = w.ticket_user or "?"
        self.query_one("#flow-box", Static).update(
            f"1  start → {user}/<ticket>\n"
            f"2  to-developer? (-dev)\n"
            f"3  ready-master (rebase)\n"
            f"4  PR → {w.master_branch} → deploy (admin)"
        )
        set_ui_hooks(say_fn=self._say_hook, confirm_fn=self._confirm_hook, confirm_prod_fn=None)
        self._log("OK", "Git Manager TUI  ·  tema soft-rose (Posting/Bagels)")
        self._log("INFO", f"role={cfg.role}  user={user}")
        self._log("INFO", f"{w.developer_branch} → {w.integracion_branch} → {w.master_branch}")
        self._log("INFO", "Ctrl+P palette  ·  s status  ·  q salir")
        self._sync_cfg_visibility()
        if cfg.is_admin():
            self._cfg_env_focus = self._cfg_select("#cfg-env")
            self._set_env_caption(self._cfg_env_focus)
            self._cfg_area_focus = self._cfg_select("#cfg-area")
            if self._cfg_area_focus and self._cfg_area_focus != "_none_":
                self._set_area_caption(self._cfg_area_focus)

    def on_unmount(self) -> None:
        set_ui_hooks(None, None, None)

    def _meta_line(self, cfg) -> str:
        short = cfg.repo_path.replace("\\", "/")
        if len(short) > 40:
            short = "…" + short[-38:]
        u = cfg.workflow.ticket_user or "?"
        return f"role={cfg.role}  user={u}  {short}"

    def _log(self, kind: str, msg: str) -> None:
        # Colores Rich alineados al theme (bright_red = ANSI seguro)
        styles = {
            "INFO": ("bright_red", "·"),
            "OK": ("green", "+"),
            "WARN": ("yellow", "!"),
            "ERR": ("bright_red", "x"),
            "CYAN": ("red", "·"),
        }
        color, icon = styles.get(kind, ("white", "·"))
        ts = datetime.now().strftime("%H:%M:%S")
        try:
            self.query_one("#log", RichLog).write(f"[dim]{ts}[/]  [{color}]{icon}[/]  {msg}")
        except Exception:
            pass

    def _say_hook(self, kind: str, msg: str) -> None:
        if threading.current_thread() is threading.main_thread():
            self._log(kind, msg)
        else:
            self.call_from_thread(self._log, kind, msg)

    def _confirm_hook(self, lines: list[str]) -> bool:
        return True

    def _set_status(self, text: str) -> None:
        try:
            prefix = "… " if self._busy else ""
            self.query_one("#status-bar", Static).update(f"{prefix}{text}")
        except Exception:
            pass

    def _ticket(self) -> str:
        t = self.query_one("#ticket", Input).value.strip()
        if not t:
            self._log("WARN", "Indique la clave del ticket (ej. PROJ-123).")
            return ""
        return t

    def action_clear_log(self) -> None:
        self.query_one("#log", RichLog).clear()
        self._log("INFO", "Log limpio")

    def action_help_msg(self) -> None:
        self._log("INFO", "q salir · Ctrl+L limpiar · s status · Ctrl+P palette · Tab foco")

    async def action_do_status(self) -> None:
        t = self._ticket()
        if t:
            await self._run_companion(["status", "--ticket", t], "status")

    @on(Button.Pressed, "#c-start")
    async def on_start(self) -> None:
        t = self._ticket()
        if t:
            await self._run_companion(["start", "--ticket", t, "-y"], "start")

    @on(Button.Pressed, "#c-status")
    async def on_status(self) -> None:
        t = self._ticket()
        if t:
            await self._run_companion(["status", "--ticket", t], "status")

    @on(Button.Pressed, "#c-todev")
    async def on_todev(self) -> None:
        t = self._ticket()
        if t:
            await self._run_companion(["to-developer", "--ticket", t, "-y"], "to-developer")

    @on(Button.Pressed, "#c-sync")
    async def on_sync(self) -> None:
        t = self._ticket()
        if t:
            await self._run_companion(["sync", "--ticket", t], "sync dry-run")

    @on(Button.Pressed, "#c-sync-apply")
    async def on_sync_apply(self) -> None:
        t = self._ticket()
        if not t:
            return
        ok = await self.push_screen_wait(
            ConfirmModal("Sync APPLY", f"¿Merge Developer → {{user}}/{t}-dev?")
        )
        if ok:
            await self._run_companion(["sync", "--ticket", t, "--apply", "-y"], "sync apply")

    @on(Button.Pressed, "#c-conflicts")
    async def on_conflicts(self) -> None:
        t = self._ticket()
        if not t:
            return
        vs = self.query_one("#vs-select", Select).value or "developer"
        await self._run_companion(["conflicts", "--ticket", t, "--vs", str(vs)], "conflicts")

    @on(Button.Pressed, "#c-version")
    async def on_version(self) -> None:
        t = self._ticket()
        if t:
            await self._run_companion(["version", "--ticket", t], "version")

    @on(Button.Pressed, "#c-prep")
    async def on_prep(self) -> None:
        t = self._ticket()
        if t:
            await self._run_companion(["ready-master", "--ticket", t], "ready-master dry")

    @on(Button.Pressed, "#c-prep-apply")
    async def on_prep_apply(self) -> None:
        t = self._ticket()
        if not t:
            return
        ok = await self.push_screen_wait(
            ConfirmModal(
                "Ready-master APPLY",
                f"¿Rebase {{user}}/{t} sobre Master?\nSin cherry-pick.",
            )
        )
        if ok:
            await self._run_companion(
                ["ready-master", "--ticket", t, "--apply", "-y"], "ready-master apply"
            )

    @on(Button.Pressed, "#c-track")
    async def on_track(self) -> None:
        t = self._ticket()
        if t:
            await self._run_companion(["track", "--ticket", t, "--refresh"], "track")

    @on(Button.Pressed, "#c-cleanup")
    async def on_cleanup(self) -> None:
        t = self._ticket()
        if t:
            await self._run_companion(["cleanup", "--ticket", t], "cleanup dry")

    @on(Button.Pressed, "#c-notify")
    async def on_notify(self) -> None:
        t = self._ticket()
        if t:
            await self._run_companion(["notify-owners", "--ticket", t], "notify-owners")

    def _cfg_set(self, wid: str, value: str) -> None:
        try:
            self.query_one(wid, Input).value = value
        except Exception:
            pass

    def _cfg_get(self, wid: str, default: str = "") -> str:
        try:
            return self.query_one(wid, Input).value.strip()
        except Exception:
            return default

    def _cfg_check(self, wid: str, default: bool = False) -> bool:
        try:
            return bool(self.query_one(wid, Checkbox).value)
        except Exception:
            return default

    def _cfg_select(self, wid: str, default: str = "") -> str:
        try:
            return str(self.query_one(wid, Select).value or default)
        except Exception:
            return default

    def _set_env_caption(self, name: str) -> None:
        try:
            self.query_one("#cfg-env-caption", Static).update(
                f"Editando «{name or '?'}». Cambiar el desplegable guarda "
                f"estos campos en el ambiente anterior."
            )
        except Exception:
            pass

    def _persist_env_form(self, name: str) -> None:
        """Escribe el formulario actual en config.json bajo environments[name]."""
        if not name:
            return

        def _write(c):
            c.environments[name] = self._read_env_from_form()

        self.store.edit(_write)

    def _fill_env_form(self, name: str) -> None:
        cfg = self.store.load()
        ev = cfg.environments.get(name) or Environment()
        self._cfg_set("#cfg-env-branch", ev.branch)
        self._cfg_set("#cfg-env-base", ev.base_branch)
        self._cfg_set("#cfg-env-sbx", ev.sandbox_schema)
        self._cfg_set("#cfg-ora-dsn", ev.oracle.dsn)
        self._cfg_set("#cfg-ora-user", ev.oracle.user)
        self._cfg_set("#cfg-ora-password", ev.oracle.password)
        self._cfg_set("#cfg-ora-schema", ev.oracle.schema)
        try:
            self.query_one("#cfg-env-prod", Checkbox).value = ev.prod
            self.query_one("#cfg-env-sandbox", Checkbox).value = ev.sandbox
        except Exception:
            pass
        self._cfg_env_focus = name
        self._set_env_caption(name)
        self._sync_cfg_visibility()

    def _refresh_env_select(self, select_name: str | None = None) -> None:
        cfg = self.store.load()
        opts = [(e, e) for e in sorted(cfg.environments.keys())]
        if not opts:
            opts = [("mrdd", "mrdd")]
        try:
            sel = self.query_one("#cfg-env", Select)
            sel.set_options(opts)
            pick = select_name if select_name and select_name in cfg.environments else opts[0][1]
            sel.value = pick
            self._fill_env_form(pick)
        except Exception as ex:
            self._log("WARN", f"env select: {ex}")

    def _read_env_from_form(self) -> Environment:
        port_ignored = Environment(
            branch=self._cfg_get("#cfg-env-branch"),
            base_branch=self._cfg_get("#cfg-env-base"),
            prod=self._cfg_check("#cfg-env-prod"),
            sandbox=self._cfg_check("#cfg-env-sandbox"),
            sandbox_schema=self._cfg_get("#cfg-env-sbx"),
            oracle=Oracle(
                dsn=self._cfg_get("#cfg-ora-dsn"),
                user=self._cfg_get("#cfg-ora-user"),
                password=self._cfg_get("#cfg-ora-password"),
                schema=self._cfg_get("#cfg-ora-schema"),
            ),
        )
        return port_ignored

    def _set_block_visible(self, wid: str, visible: bool) -> None:
        """Show/hide optional blocks; keep cfg-block so height:auto applies."""
        try:
            w = self.query_one(wid)
            w.add_class("cfg-block")
            if visible:
                w.remove_class("hidden")
                w.display = True
            else:
                w.add_class("hidden")
                w.display = False
        except Exception:
            return
        # solo relayout — no scroll_to (empuja al fondo y molesta)
        try:
            self.query_one("#tab-config VerticalScroll").refresh(layout=True)
        except Exception:
            pass

    def _sync_cfg_visibility(self) -> None:
        """Muestra solo bloques opcionales que aplican."""
        smtp = self._cfg_select("#cfg-email-provider", "smtp") != "http"
        self._set_block_visible("#cfg-smtp-block", smtp)
        self._set_block_visible("#cfg-http-block", not smtp)
        self._set_block_visible("#cfg-email-auth-block", self._cfg_check("#cfg-email-auth"))
        self._set_block_visible("#cfg-email-http-auth-block", self._cfg_check("#cfg-email-http-auth"))
        self._set_block_visible("#cfg-pr-auth-block", self._cfg_check("#cfg-pr-auth"))
        self._set_block_visible("#cfg-sbx-block", self._cfg_check("#cfg-env-sandbox"))

    @on(Select.Changed, "#cfg-email-provider")
    def on_cfg_email_provider(self, _event: Select.Changed) -> None:
        self._sync_cfg_visibility()

    @on(Checkbox.Changed, "#cfg-email-auth")
    def on_cfg_email_auth(self, _event: Checkbox.Changed) -> None:
        self._sync_cfg_visibility()

    @on(Checkbox.Changed, "#cfg-email-http-auth")
    def on_cfg_email_http_auth(self, _event: Checkbox.Changed) -> None:
        self._sync_cfg_visibility()

    @on(Checkbox.Changed, "#cfg-pr-auth")
    def on_cfg_pr_auth(self, _event: Checkbox.Changed) -> None:
        self._sync_cfg_visibility()

    @on(Checkbox.Changed, "#cfg-env-sandbox")
    def on_cfg_sandbox(self, _event: Checkbox.Changed) -> None:
        self._sync_cfg_visibility()

    def _parse_csv(self, text: str) -> list[str]:
        return [x.strip() for x in text.split(",") if x.strip()]

    def _set_area_caption(self, name: str) -> None:
        try:
            self.query_one("#cfg-area-caption", Static).update(
                f"Editando área «{name or '?'}». Guardar esta área escribe coordinador y autores."
            )
        except Exception:
            pass

    def _read_area_from_form(self, area_id: str) -> EmailArea:
        return EmailArea(
            id=area_id,
            label=self._cfg_get("#cfg-area-label") or area_id,
            coordinator=self._cfg_get("#cfg-area-coord"),
            authors=self._parse_csv(self._cfg_get("#cfg-area-authors")),
        )

    def _fill_area_form(self, name: str) -> None:
        cfg = self.store.load()
        ar = cfg.email.areas.get(name) or EmailArea(id=name)
        self._filling_area = True
        try:
            self._cfg_set("#cfg-area-label", ar.label)
            self._cfg_set("#cfg-area-coord", ar.coordinator)
            self._cfg_set("#cfg-area-authors", ", ".join(ar.authors))
            self._cfg_area_focus = name
            self._set_area_caption(name)
        finally:
            self._filling_area = False

    def _persist_area_form(self, name: str) -> None:
        if not name or name == "_none_":
            return

        def _write(c):
            c.email.areas[name] = self._read_area_from_form(name)

        self.store.edit(_write)

    def _refresh_area_select(self, select_name: str | None = None) -> None:
        cfg = self.store.load()
        opts = [
            (f"{a.label or aid} ({aid})", aid)
            for aid, a in sorted(cfg.email.areas.items())
        ] or [("— sin áreas —", "_none_")]
        try:
            sel = self.query_one("#cfg-area", Select)
            sel.set_options(opts)
            pick = select_name if select_name and select_name in cfg.email.areas else opts[0][1]
            sel.value = pick
            if pick != "_none_":
                self._fill_area_form(pick)
            else:
                self._cfg_set("#cfg-area-label", "")
                self._cfg_set("#cfg-area-coord", "")
                self._cfg_set("#cfg-area-authors", "")
                self._cfg_area_focus = ""
                self._set_area_caption("(ninguna)")
        except Exception as ex:
            self._log("WARN", f"area select: {ex}")

    def _apply_cfg_form_to(self, c) -> None:
        c.workflow.ticket_user = self._cfg_get("#cfg-ticket-user")
        c.workflow.master_branch = self._cfg_get("#cfg-master") or c.workflow.master_branch
        c.workflow.developer_branch = self._cfg_get("#cfg-developer") or c.workflow.developer_branch
        c.workflow.integracion_branch = self._cfg_get("#cfg-integracion") or c.workflow.integracion_branch
        try:
            self.query_one("#cfg-repo", Input)
        except Exception:
            return
        c.repo_path = self._cfg_get("#cfg-repo") or c.repo_path
        c.pr_provider = self._cfg_select("#cfg-pr-provider", c.pr_provider)
        c.pr_remote = self._cfg_get("#cfg-pr-remote") or c.pr_remote
        if self._cfg_check("#cfg-pr-auth"):
            c.pr_api_user = self._cfg_get("#cfg-pr-user")
            c.pr_api_token = self._cfg_get("#cfg-pr-token")
        else:
            c.pr_api_user = ""
            c.pr_api_token = ""
        c.stop_on_error = self._cfg_check("#cfg-stop-on-error", c.stop_on_error)
        c.fetch_on_checkout = self._cfg_check("#cfg-fetch", c.fetch_on_checkout)
        c.dry_run = self._cfg_check("#cfg-dry-default", c.dry_run)
        tz = self._cfg_select("#cfg-traza-mode", "block")
        c.traza.enabled = tz != "off"
        c.traza.allow = tz == "allow"
        env_name = self._cfg_select("#cfg-env")
        if env_name:
            c.environments[env_name] = self._read_env_from_form()
        c.email.enabled = self._cfg_check("#cfg-email-enabled", c.email.enabled)
        c.email.provider = self._cfg_select("#cfg-email-provider", c.email.provider)
        c.email.smtp_host = self._cfg_get("#cfg-email-host")
        try:
            c.email.smtp_port = int(self._cfg_get("#cfg-email-port") or "587")
        except ValueError:
            c.email.smtp_port = 587
        c.email.use_tls = self._cfg_check("#cfg-email-tls", c.email.use_tls)
        c.email.endpoint = self._cfg_get("#cfg-email-endpoint")
        c.email.from_addr = self._cfg_get("#cfg-email-from")
        if self._cfg_check("#cfg-email-auth"):
            c.email.user = self._cfg_get("#cfg-email-user")
            c.email.password = self._cfg_get("#cfg-email-password")
        else:
            c.email.user = ""
            c.email.password = ""
        if self._cfg_check("#cfg-email-http-auth"):
            c.email.api_token = self._cfg_get("#cfg-email-token")
        else:
            c.email.api_token = ""
        always = [x.strip() for x in self._cfg_get("#cfg-email-always").split(",") if x.strip()]
        c.email.coordinators_always = always
        area_id = self._cfg_select("#cfg-area")
        if area_id and area_id != "_none_":
            area = self._read_area_from_form(area_id)
            c.email.areas[area_id] = area
            c.email.coordinators_by_author = _by_author_from_areas(c.email.areas)

    def _reload_cfg_form(self) -> None:
        cfg = self.store.load()
        w = cfg.workflow
        self._cfg_set("#cfg-ticket-user", w.ticket_user or "")
        self._cfg_set("#cfg-master", w.master_branch)
        self._cfg_set("#cfg-developer", w.developer_branch)
        self._cfg_set("#cfg-integracion", w.integracion_branch)
        if not cfg.is_admin():
            return
        try:
            self.query_one("#cfg-repo", Input)
        except Exception:
            return
        self._cfg_set("#cfg-repo", cfg.repo_path)
        try:
            self.query_one("#cfg-pr-provider", Select).value = (
                cfg.pr_provider if cfg.pr_provider in ("auto", "bitbucket", "github") else "auto"
            )
        except Exception:
            pass
        self._cfg_set("#cfg-pr-remote", cfg.pr_remote)
        self._cfg_set("#cfg-pr-user", cfg.pr_api_user)
        self._cfg_set("#cfg-pr-token", cfg.pr_api_token)
        try:
            self.query_one("#cfg-pr-auth", Checkbox).value = bool(cfg.pr_api_user or cfg.pr_api_token)
            self.query_one("#cfg-stop-on-error", Checkbox).value = cfg.stop_on_error
            self.query_one("#cfg-fetch", Checkbox).value = cfg.fetch_on_checkout
            self.query_one("#cfg-dry-default", Checkbox).value = cfg.dry_run
            tz = "off" if not cfg.traza.enabled else ("allow" if cfg.traza.allow else "block")
            self.query_one("#cfg-traza-mode", Select).value = tz
            self.query_one("#cfg-email-enabled", Checkbox).value = cfg.email.enabled
            self.query_one("#cfg-email-provider", Select).value = (
                cfg.email.provider if cfg.email.provider in ("smtp", "http") else "smtp"
            )
            self.query_one("#cfg-email-auth", Checkbox).value = bool(cfg.email.user or cfg.email.password)
            self.query_one("#cfg-email-http-auth", Checkbox).value = bool(cfg.email.api_token)
            self.query_one("#cfg-email-tls", Checkbox).value = cfg.email.use_tls
        except Exception:
            pass
        self._cfg_set("#cfg-email-host", cfg.email.smtp_host)
        self._cfg_set("#cfg-email-port", str(cfg.email.smtp_port))
        self._cfg_set("#cfg-email-endpoint", cfg.email.endpoint)
        self._cfg_set("#cfg-email-from", cfg.email.from_addr)
        self._cfg_set("#cfg-email-user", cfg.email.user)
        self._cfg_set("#cfg-email-password", cfg.email.password)
        self._cfg_set("#cfg-email-token", cfg.email.api_token)
        self._cfg_set("#cfg-email-always", ", ".join(cfg.email.coordinators_always))
        cur = self._cfg_select("#cfg-env")
        self._refresh_env_select(cur if cur in cfg.environments else None)
        area_cur = self._cfg_select("#cfg-area")
        self._refresh_area_select(area_cur if area_cur in cfg.email.areas else None)
        self._sync_cfg_visibility()

    @on(Select.Changed, "#cfg-env")
    def on_cfg_env_changed(self, event: Select.Changed) -> None:
        if event.value is Select.BLANK or event.value is None:
            return
        new = str(event.value)
        prev = self._cfg_env_focus
        if prev and prev != new and prev in self.store.load().environments:
            self._persist_env_form(prev)
            self._log("OK", f"Ambiente «{prev}» guardado al cambiar")
        self._fill_env_form(new)
        self._log("INFO", f"Editando ambiente «{new}»")

    @on(Button.Pressed, "#cfg-env-save")
    async def on_cfg_env_save(self) -> None:
        if not self.store.load().is_admin():
            return
        name = self._cfg_select("#cfg-env") or self._cfg_env_focus
        if not name:
            self._log("WARN", "No hay ambiente seleccionado.")
            return
        self._persist_env_form(name)
        self._cfg_env_focus = name
        try:
            dep = self.query_one("#env-select", Select)
            opts = [(e, e) for e in sorted(self.store.load().environments.keys())]
            if opts:
                dep.set_options(opts)
        except Exception:
            pass
        self._log("OK", f"Ambiente «{name}» guardado")

    @on(Button.Pressed, "#cfg-save")
    async def on_cfg_save(self) -> None:
        self.store.edit(self._apply_cfg_form_to)
        cfg = self.store.load()
        self.query_one("#meta", Static).update(self._meta_line(cfg))
        try:
            dep = self.query_one("#env-select", Select)
            opts = [(e, e) for e in sorted(cfg.environments.keys())]
            if opts:
                dep.set_options(opts)
        except Exception:
            pass
        self._cfg_env_focus = self._cfg_select("#cfg-env") or self._cfg_env_focus
        self._log("OK", f"Config guardada  user={cfg.workflow.ticket_user}")

    @on(Button.Pressed, "#cfg-reload")
    async def on_cfg_reload(self) -> None:
        self._reload_cfg_form()
        self._log("INFO", "Config recargada en formulario")

    @on(Button.Pressed, "#cfg-env-add")
    async def on_cfg_env_add(self) -> None:
        if not self.store.load().is_admin():
            return
        name = self._cfg_get("#cfg-env-new").lower().replace(" ", "")
        if not name:
            self._log("WARN", "Escriba un nombre (ej. mrdd) para crear el ambiente.")
            return
        cfg = self.store.load()
        if name in cfg.environments:
            ok = await self.push_screen_wait(
                ConfirmModal("Sobrescribir", f"Ambiente '{name}' ya existe. ¿Reemplazar con el form actual?")
            )
            if not ok:
                return

        def _add(c):
            base = self._read_env_from_form()
            if not base.branch:
                base.branch = c.workflow.developer_branch
                base.base_branch = c.workflow.developer_branch
            c.environments[name] = base

        self.store.edit(_add)
        self._cfg_set("#cfg-env-new", "")
        self._refresh_env_select(name)
        self._cfg_env_focus = name
        self._log("OK", f"Ambiente «{name}» creado (copia de lo que había en el form)")

    @on(Button.Pressed, "#cfg-env-del")
    async def on_cfg_env_del(self) -> None:
        if not self.store.load().is_admin():
            return
        name = self._cfg_select("#cfg-env")
        if not name:
            return
        cfg = self.store.load()
        if len(cfg.environments) <= 1:
            self._log("ERR", "Debe quedar al menos un ambiente en la config.")
            return
        ok = await self.push_screen_wait(
            ConfirmModal(
                "Borrar ambiente",
                f"¿Quitar '{name}' de la config?\nNo borra nada en Oracle ni en Git.",
            )
        )
        if not ok:
            return

        def _del(c):
            c.environments.pop(name, None)

        self.store.edit(_del)
        self._refresh_env_select(None)
        self._cfg_env_focus = self._cfg_select("#cfg-env")
        self._log("OK", f"Ambiente «{name}» quitado de la config (Oracle y Git intactos)")

    @on(Select.Changed, "#cfg-area")
    def on_cfg_area_changed(self, event: Select.Changed) -> None:
        if self._filling_area:
            return
        if event.value is Select.BLANK or event.value is None:
            return
        new = str(event.value)
        if new == "_none_":
            return
        prev = self._cfg_area_focus
        if prev and prev != new and prev in self.store.load().email.areas:
            self._persist_area_form(prev)
            self._log("OK", f"Área «{prev}» guardada al cambiar")
        self._fill_area_form(new)
        self._log("INFO", f"Editando área «{new}»")

    @on(Button.Pressed, "#cfg-area-save")
    async def on_cfg_area_save(self) -> None:
        if not self.store.load().is_admin():
            return
        name = self._cfg_select("#cfg-area") or self._cfg_area_focus
        if not name or name == "_none_":
            self._log("WARN", "No hay área seleccionada. Cree una primero.")
            return
        self._persist_area_form(name)
        self._cfg_area_focus = name
        self._refresh_area_select(name)
        self._log("OK", f"Área «{name}» guardada")

    @on(Button.Pressed, "#cfg-area-add")
    async def on_cfg_area_add(self) -> None:
        if not self.store.load().is_admin():
            return
        name = _slug_area(self._cfg_get("#cfg-area-new"))
        if not self._cfg_get("#cfg-area-new"):
            self._log("WARN", "Escriba un id (ej. bdd, web, data).")
            return
        cfg = self.store.load()
        if name in cfg.email.areas:
            ok = await self.push_screen_wait(
                ConfirmModal("Sobrescribir", f"Área '{name}' ya existe. ¿Reemplazar con el form?")
            )
            if not ok:
                return

        def _add(c):
            base = self._read_area_from_form(name)
            if not base.label:
                base.label = name
            c.email.areas[name] = base

        self.store.edit(_add)
        self._cfg_set("#cfg-area-new", "")
        self._refresh_area_select(name)
        self._cfg_area_focus = name
        self._log("OK", f"Área «{name}» creada")

    @on(Button.Pressed, "#cfg-area-del")
    async def on_cfg_area_del(self) -> None:
        if not self.store.load().is_admin():
            return
        name = self._cfg_select("#cfg-area")
        if not name or name == "_none_":
            return
        ok = await self.push_screen_wait(
            ConfirmModal("Quitar área", f"¿Quitar el área '{name}' de la config de email?")
        )
        if not ok:
            return

        def _del(c):
            c.email.areas.pop(name, None)

        self.store.edit(_del)
        self._refresh_area_select(None)
        self._cfg_area_focus = self._cfg_select("#cfg-area")
        if self._cfg_area_focus == "_none_":
            self._cfg_area_focus = ""
        self._log("OK", f"Área «{name}» quitada")

    @on(Button.Pressed, "#deploy")
    async def on_deploy(self) -> None:
        if not self.store.load().is_admin():
            self._log("ERR", "Deployer solo con role=admin")
            return
        env = str(self.query_one("#env-select", Select).value or "")
        src = str(self.query_one("#src-select", Select).value or "pr")
        ref = self.query_one("#ref", Input).value.strip()
        dry = self.query_one("#dry", Checkbox).value
        dml = self.query_one("#dml", Checkbox).value
        dirty = self.query_one("#dirty", Checkbox).value
        traza = self.query_one("#traza", Checkbox).value
        if not env or not ref:
            self._log("WARN", "Ambiente y PR#/SHA requeridos.")
            return
        pr = commit = None
        if src == "pr":
            if not ref.isdigit():
                self._log("WARN", "PR debe ser número.")
                return
            pr = int(ref)
        else:
            if len(ref) < 7:
                self._log("WARN", "SHA corto.")
                return
            commit = ref

        cfg = self.store.load()
        try:
            e = cfg.env(env)
        except Exception as ex:
            self._log("ERR", str(ex))
            return

        summary = (
            f"Ambiente: {env} → {e.branch}\n"
            f"Fuente: {'PR #' + str(pr) if pr else 'Commit ' + (commit or '')[:12]}\n"
            f"Modo: {'dry-run' if dry else ('solo DML' if dml else 'deploy')}"
        )
        if e.prod and not dry:
            summary += "\nPRODUCCION: si"
        ok = await self.push_screen_wait(ConfirmModal("Confirmar deploy", summary))
        if not ok:
            return
        if e.prod and not dry:
            typed = await self.push_screen_wait(
                PromptModal("PRODUCCION", f"Escriba exactamente: {env}")
            )
            if not typed or typed.strip().lower() != env.lower():
                self._log("WARN", "Confirmación de producción cancelada.")
                return

        ora_user = e.oracle.user
        ora_password = e.oracle.password
        if not dry:
            if not e.oracle.dsn.strip():
                self._log("ERR", f"DSN Oracle vacío en «{env}». Configúrelo antes.")
                return
            if not ora_user.strip():
                typed = await self.push_screen_wait(
                    PromptModal("Oracle", f"Usuario Oracle para «{env}» (solo esta sesión)")
                )
                if not typed or not typed.strip():
                    self._log("WARN", "Usuario Oracle cancelado.")
                    return
                ora_user = typed.strip()
            if not ora_password:
                typed = await self.push_screen_wait(
                    PromptModal(
                        "Oracle",
                        f"Contraseña Oracle para «{env}» (solo esta sesión, no se guarda)",
                        password=True,
                    )
                )
                if typed is None:
                    self._log("WARN", "Contraseña Oracle cancelada.")
                    return
                if not typed:
                    self._log("ERR", "Contraseña Oracle requerida.")
                    return
                ora_password = typed

        await self._run_deploy(
            env, pr, commit, dry, dml, dirty, traza,
            ora_user=ora_user, ora_password=ora_password,
        )

    async def _run_companion(self, argv: list[str], title: str) -> None:
        if self._busy:
            self._log("WARN", "Espere a que termine la acción actual.")
            return
        self._busy = True
        self._set_status(f"Ejecutando: {title}")
        self._log("INFO", f"── {title} ──")

        def job() -> int:
            try:
                return run_companion_cli(self.store.load(), argv)
            except Exception as e:
                self.call_from_thread(self._log, "ERR", str(e))
                return 1

        code = await self._thread(job)
        self._busy = False
        self._set_status(f"Listo · exit {code}")
        self._log("OK" if code == 0 else "WARN", f"fin {title} (exit={code})")

    async def _run_deploy(
        self, env: str, pr: int | None, commit: str | None,
        dry: bool, dml: bool, dirty: bool, traza: bool,
        ora_user: str = "", ora_password: str = "",
    ) -> None:
        if self._busy:
            self._log("WARN", "Espere a que termine la acción actual.")
            return
        self._busy = True
        self._set_status("Ejecutando: deploy")
        self._log("INFO", "── deploy ──")

        def job() -> int:
            try:
                cfg = self.store.load()
                if not dry and env in cfg.environments:
                    cur = cfg.environments[env]
                    cur.oracle = Oracle(
                        dsn=cur.oracle.dsn,
                        user=ora_user or cur.oracle.user,
                        password=ora_password if ora_password != "" else cur.oracle.password,
                        schema=cur.oracle.schema,
                    )
                req = DeployRequest(
                    env, "pr" if pr else "commit", pr, commit,
                    dry, dml, dirty, None, traza,
                )
                return run_deploy(cfg, req)
            except Exception as e:
                self.call_from_thread(self._log, "ERR", str(e))
                return 1

        code = await self._thread(job)
        self._busy = False
        self.exit_code = code
        self._set_status(f"Listo · exit {code}")
        self._log("OK" if code == 0 else "WARN", f"fin deploy (exit={code})")

    async def _thread(self, fn: Callable[[], int]) -> int:
        box: list[int] = []
        ev = threading.Event()

        def wrap() -> None:
            try:
                box.append(fn())
            finally:
                ev.set()

        threading.Thread(target=wrap, daemon=True).start()
        while not ev.is_set():
            await asyncio.sleep(0.05)
        return box[0] if box else 1


def run_tui(store: Store) -> int:
    try:
        import textual  # noqa: F401
    except ImportError:
        from .core import say
        say("ERR", "Falta Textual. Instale: pip install -r requirements.txt")
        return 1
    _enable_windows_color()
    app = GitManagerTui(store)
    result = app.run()
    return int(result) if isinstance(result, int) else app.exit_code
