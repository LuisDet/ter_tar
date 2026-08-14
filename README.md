# Git Manager

Deployer Oracle (PL/SQL) + Companion Git para el flujo ticket → Developer → Master.

## Layout

```text
Git-b/
  main.py              # entrada: python main.py …
  gm/                  # código del producto
  tests/               # unittest
  launchers/           # .bat (también hay wrappers en la raíz)
  config.example.json  # plantilla
  config.json          # local (gitignored)
  logs/                # audit / deploy logs (gitignored)
  _local/              # basura/scratch local (gitignored)
```

## Install

```text
pip install -r requirements.txt
```

Copia `config.example.json` → `config.json` y completa repo, Oracle, email y áreas.

## Entrada

| Comando | Uso |
|---------|-----|
| `python main.py` / `python -m gm` | Menú interactivo |
| `python main.py tui` | TUI Textual (UI oficial) |
| `python main.py companion …` | Flujo de ramas |
| `python main.py deploy …` | Deploy a Oracle |
| `python main.py config …` | Config CLI / `email-test` |
| `git-manager.bat` / `git-manager-tui.bat` | Atajos Windows |

La TUI **no** renderiza bien en el terminal del agente de Cursor. Usá PowerShell o Windows Terminal aparte.

## Dry-run vs apply

- **Companion** `sync` / `ready-master` / `cleanup`: dry-run por defecto; mutan con `--apply`.
- **Deploy** `--dry-run`: Git + validadores en disco; **no** conecta Oracle ni envía mail de deploy.
- Deploy real: sin `--dry-run`, solo en ambientes `prod: false` salvo confirmación tipada en prod.

## Email

```text
python main.py config email-test
```

Conflicto → solo autor. Prod → autor + always + coord de área. No-prod → sin coord de área.

## Tests

```text
python -m unittest discover -v -s tests -p "test_*.py"
```

## Notas

- Conflictos de Companion = solape de objetos (stems), no versiones de comentarios.
- `oracledb` requiere cliente Oracle (Instant Client) en el PATH para deploys reales.
