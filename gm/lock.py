"""Lock por ambiente: evita dos deploys concurrentes al mismo schema/repo."""

from __future__ import annotations

import os
from pathlib import Path

from .config import ROOT
from .core import DeployError


class DeployLock:
    """Archivo exclusivo `.deploy_{env}.lock`. ponytail: sin flock; basta en 1 PC."""

    def __init__(self, env_name: str, root: Path | None = None):
        self.path = (root or ROOT) / f".deploy_{env_name.strip().lower()}.lock"

    def __enter__(self) -> "DeployLock":
        try:
            fd = os.open(str(self.path), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                who = self.path.read_text(encoding="utf-8").strip()
            except OSError:
                who = "?"
            raise DeployError(
                f"Ya hay un deploy en curso para este ambiente ({who}). "
                f"Si quedó colgado, borre {self.path.name}."
            )
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(f"pid={os.getpid()}")
        return self

    def __exit__(self, *_exc) -> None:
        try:
            self.path.unlink(missing_ok=True)
        except OSError:
            pass
