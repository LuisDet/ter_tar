"""Carga y manejo de .ignore_objects: objetos que se toleran inválidos en BD."""

from __future__ import annotations

from pathlib import Path

from .config import ROOT

DEFAULT_IGNORE_PATH = ROOT / ".ignore_objects"


class IgnoreList:
    """Conjunto de nombres de objetos que el deploy debe tolerar inválidos.

    El archivo de configuración usa un nombre por línea; se ignoran líneas
    vacías y comentarios que empiecen con '#'.
    """

    def __init__(self, names: set[str]):
        self._names = {n.upper() for n in names}

    def is_ignored(self, name: str) -> bool:
        return name.upper() in self._names

    @classmethod
    def load(cls, path: Path | None = None) -> "IgnoreList":
        """Carga la lista desde `path` o desde `.ignore_objects` en el proyecto."""
        path = path or DEFAULT_IGNORE_PATH
        ignored: set[str] = set()
        if path.is_file():
            for ln in path.read_text(encoding="utf-8").splitlines():
                ln = ln.split("#", 1)[0].strip()
                if ln:
                    ignored.add(ln)
        return cls(ignored)
