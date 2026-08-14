"""Constantes, errores, colores y utilidades de terminal."""

import os
import sys

# Orden global: CREATE+.pdc → ALTER → SEQ+.pdc → INDEX+.pdc → PL/SQL+.pdc → TRG+.pdc → DML
FILE_TYPE = {"SP": ("PROCEDURE", "COMPILE"), "SF": ("FUNCTION", "COMPILE"),
             "SPB": ("PACKAGE", "COMPILE BODY"), "SPS": ("PACKAGE", "COMPILE"),
             "TRG": ("TRIGGER", "COMPILE")}
PLSQL_EXT = frozenset(FILE_TYPE)

# Marcadores de ruta (convención MRD)
PATH_TABLE, PATH_SEQ, PATH_INDEX = "/TABLE/", "/SEQ/", "/INDEX/"
PATH_ALTER, PATH_DML, PATH_PDC = "/ALTER/", "/DML/", "/PDC/"

# --- Excepciones ---
class DeployError(Exception): pass
class GitError(DeployError): pass
class SqlFileError(DeployError): pass
class OracleConfigError(DeployError): pass

# --- Colores ANSI ---
_C = {
    "INFO":    "\033[96m",      # cyan claro
    "OK":      "\033[92m",      # verde
    "WARN":    "\033[93m",      # amarillo
    "ERR":     "\033[91m",      # rojo
    "BOLD":    "\033[1m",
    "DIM":     "\033[2m",       # atenuado
    "ITALIC":  "\033[3m",
    "UL":      "\033[4m",       # subrayado
    "INVERT":  "\033[7m",       # invertido
    "END":     "\033[0m",
    "CYAN":    "\033[36m",
    "MAGENTA": "\033[35m",
    "BLUE":    "\033[34m",
    "WHITE":   "\033[97m",
    "GRAY":    "\033[90m",
}

# --- Iconos ASCII-safe ---
_ICO = {
    "INFO":  "i",
    "OK":    "+",
    "WARN":  "!",
    "ERR":   "x",
    "ARROW": ">",
    "DOT":   "*",
    "PROMPT":"$",
}

# --- Caracteres de caja Unicode (fallback ASCII) ---
_UTF8 = sys.stdout.encoding and sys.stdout.encoding.lower().replace("-", "") in ("utf8", "utf_8")

if _UTF8:
    _B = {
        "tl": "\u256d", "tr": "\u256e", "bl": "\u2570", "br": "\u256f",
        "h":  "\u2500", "v":  "\u2502",
        "lt": "\u251c", "rt": "\u2524",
    }
else:
    _B = {
        "tl": "+", "tr": "+", "bl": "+", "br": "+",
        "h":  "-", "v":  "|",
        "lt": "+", "rt": "+",
    }

# Ancho fijo de la caja
_BOX_W = 56


# ── Hooks GUI (opcionales; la terminal sigue igual) ───────────
_say_hook = None          # Callable[[str, str], None]
_confirm_hook = None      # Callable[[list[str]], bool]
_confirm_prod_hook = None # Callable[[str], bool]


def set_ui_hooks(say_fn=None, confirm_fn=None, confirm_prod_fn=None) -> None:
    """Redirige say/confirm a una UI. None restaura el default de terminal."""
    global _say_hook, _confirm_hook, _confirm_prod_hook
    _say_hook = say_fn
    _confirm_hook = confirm_fn
    _confirm_prod_hook = confirm_prod_fn


# ── Salida base ──────────────────────────────────────────────

def say(kind: str, msg: str) -> None:
    if _say_hook is not None:
        try:
            _say_hook(kind, msg)
        except Exception:
            pass
    ico = _ICO.get(kind, " ")
    color = _C.get(kind, "")
    text = f"  {color}{ico}{_C['END']}  {msg}{_C['END']}"
    try:
        print(text)
    except UnicodeEncodeError:
        print(text.encode(sys.stdout.encoding or "utf-8", errors="replace").decode(sys.stdout.encoding or "utf-8"))


def say_line(kind: str, label: str, value: str) -> None:
    """Imprime 'label: value' con color en el label."""
    if _say_hook is not None:
        try:
            _say_hook(kind, f"{label}: {value}")
        except Exception:
            pass
    color = _C.get(kind, "")
    print(f"  {color}{_C['BOLD']}{label}{_C['END']}: {value}")


# ── Terminal ─────────────────────────────────────────────────

def setup_terminal() -> None:
    os.system("")


def clear_screen() -> None:
    """Limpia la terminal antes de cada pantalla de menú."""
    if not sys.stdout.isatty():
        return
    if os.name == "nt":
        os.system("cls")
    else:
        print("\033[2J\033[H", end="")


# ── Cajas ────────────────────────────────────────────────────

def _box_top(w: int = _BOX_W) -> str:
    return f"  {_B['tl']}{_B['h'] * w}{_B['tr']}"


def _box_bot(w: int = _BOX_W) -> str:
    return f"  {_B['bl']}{_B['h'] * w}{_B['br']}"


def _box_mid(w: int = _BOX_W) -> str:
    return f"  {_B['lt']}{_B['h'] * w}{_B['rt']}"


def _box_row(text: str, w: int = _BOX_W, align: str = "left") -> str:
    # strip ANSI para contar chars visibles
    import re
    visible = re.sub(r'\033\[[0-9;]*m', '', text)
    pad = w - len(visible) - 2  # 2 = 1 espacio a cada lado
    if pad < 0:
        pad = 0
    if align == "center":
        left = pad // 2
        right = pad - left
        return f"  {_B['v']} {' ' * left}{text}{' ' * right} {_B['v']}"
    return f"  {_B['v']} {text}{' ' * pad} {_B['v']}"


def box_title(title: str, w: int = _BOX_W) -> None:
    """Imprime un título enmarcado."""
    print(_box_top(w))
    centered = f"{_C['BOLD']}{_C['WHITE']}{title}{_C['END']}"
    print(_box_row(centered, w, align="center"))
    print(_box_mid(w))


def box_close(w: int = _BOX_W) -> None:
    print(_box_bot(w))


def box_divider(w: int = _BOX_W) -> None:
    print(_box_mid(w))


def box_blank(w: int = _BOX_W) -> None:
    print(_box_row("", w))


# ── Entrada ──────────────────────────────────────────────────

def ask(prompt: str, default: str = "") -> str:
    arrow = f"{_C['CYAN']}{_ICO['ARROW']}{_C['END']}"
    label = f"{_C['BOLD']}{prompt}{_C['END']}"
    try:
        v = input(f"  {arrow} {label}").strip()
        return v or default
    except (EOFError, KeyboardInterrupt):
        print(); raise KeyboardInterrupt


def ask_secret(prompt: str) -> str:
    try:
        import getpass
        return getpass.getpass(f"  {_C['CYAN']}*{_C['END']} {prompt}")
    except Exception:
        return ask(prompt)


# ── Menú ─────────────────────────────────────────────────────

def menu(title: str, items: list[tuple[str, str]], back: bool = True) -> str | None:
    clear_screen()
    w = _BOX_W
    print()
    box_title(title, w)

    for i, (_, lbl) in enumerate(items, 1):
        num = f"{_C['CYAN']}{_C['BOLD']}{i}{_C['END']}"
        print(_box_row(f"  {num}  {lbl}", w))
        if i < len(items):
            box_blank(w)

    if back:
        box_divider(w)
        bkey = f"{_C['DIM']}B{_C['END']}"
        print(_box_row(f"  {bkey}  Volver", w))

    box_close(w)
    print()

    opts = "/".join(str(i) for i in range(1, len(items) + 1)) + ("/B" if back else "")
    while True:
        c = ask(f"Opcion ({opts}): ").upper()
        if back and c in ("B", "0"):
            return None
        if c.isdigit() and 1 <= int(c) <= len(items):
            return items[int(c) - 1][0]
        say("WARN", "Opcion invalida.")


# ── Confirmación ─────────────────────────────────────────────

def confirm(lines: list[str]) -> bool:
    if _confirm_hook is not None:
        return bool(_confirm_hook(lines))
    clear_screen()
    w = _BOX_W
    print()
    box_title("Confirmar", w)

    for ln in lines:
        dot = f"{_C['CYAN']}*{_C['END']}"
        print(_box_row(f"  {dot}  {ln}", w))

    box_divider(w)
    prompt = f"{_C['BOLD']}Continuar?{_C['END']} {_C['DIM']}[S/N]{_C['END']}"
    print(_box_row(f"  {prompt}", w))
    box_close(w)
    print()

    return ask("  > ").upper() in ("S", "SI", "Y", "YES")


def confirm_prod(env_name: str) -> bool:
    """Segunda confirmación: escribir el nombre exacto del ambiente de producción."""
    if _confirm_prod_hook is not None:
        return bool(_confirm_prod_hook(env_name))
    clear_screen()
    w = _BOX_W
    print()
    box_title("PRODUCCION", w)
    print(_box_row(f"  {_C['ERR']}Ambiente productivo: {env_name}{_C['END']}", w))
    print(_box_row(f"  {_C['DIM']}Escriba el nombre exacto para continuar{_C['END']}", w))
    box_close(w)
    print()
    typed = ask("  > ").strip()
    if typed.lower() != env_name.strip().lower():
        say("WARN", "Confirmacion de produccion cancelada.")
        return False
    return True


# ── Utilidades ───────────────────────────────────────────────

def mask(pwd: str) -> str:
    return "(vacio)" if not pwd else pwd[0] + "***" + pwd[-1]


def pause() -> None:
    dim = _C['DIM']
    end = _C['END']
    try:
        input(f"\n  {dim}Enter para continuar...{end}")
    except (EOFError, KeyboardInterrupt):
        print()
