# Contributing to BACnetTools

Thank you for your interest in contributing to BACnetTools!

## Development Setup

BACnetTools is pure Python (3.11+) with **no required runtime dependencies**.

```bash
git clone https://github.com/JustinANelson/BACnetTools.git
cd BACnetTools

# Editable install with dev tools (ruff)
pip install -e ".[dev]"

# Optional: include pyserial for live RS-485 MS/TP serial capture/device commands
pip install -e ".[capture,dev]"
```

You can also run directly from the checkout without installing:

```powershell
# PowerShell
$env:PYTHONPATH = "src"
python -m bacnet_tools --help
```

```bash
# POSIX / bash
PYTHONPATH=src python -m bacnet_tools --help
```

## Keep Site Data Out

This repository is public. Turn on the check that refuses job files, captures, points lists and reports before each commit:

```bash
git config core.hooksPath .githooks
```

To also refuse words such as a building's name, list them one per line in `.site-words`. Git ignores that file. Tests make their own captures and lists, so nothing real is needed.

## Verification Gate

Before opening a pull request, run the full verification gate:

```bash
python scripts/check.py
```

This runs:
1. Byte-compilation with warnings as errors (`compileall -W error`)
2. Linting with `ruff` (when installed)
3. JavaScript syntax check on `src/bacnet_tools/static/app.js` (when `node` is installed)
4. Full unit, integration, and architecture test suite (`unittest discover -s tests -t .`)

To run only the unit tests:

```powershell
# PowerShell
$env:PYTHONPATH = "src"; python -m unittest discover -s tests -t .
```

```bash
# POSIX / bash
PYTHONPATH=src python -m unittest discover -s tests -t .
```

## Architectural Boundaries

BACnetTools enforces strict separation between pure domain logic and I/O adapters, automatically verified by `tests/test_integration.py::ArchitectureTests`:

1. **Pure Domain Modules**:
   - `bacnet`, `decode`, `device`, `html_report`, `snapshot`
   - `mstp/{crc,frames,framer,mstp_node,analysis,compare,report,monitor,sim,scenarios}`
   - `bip/{bvlc,analysis,compare,report,monitor,sim,scenarios}`
   - `siemens/{p1,p2}`
   - Must **not** import `os`, `sys`, `socket`, `serial`, `time`, `datetime`, `pathlib`, `subprocess`, or any adapter/CLI module.
2. **Deterministic Simulation**:
   - Only `mstp/sim.py` and `bip/sim.py` may import `random`, and they must use `random.Random(cfg.seed)`.
3. **Cross-Boundary Data**:
   - Exchange data using plain dataclasses (`MstpFrame`, `BipPacket`) or JSON-compatible dicts.
4. **Zero Required Runtime Dependencies**:
   - Core features must rely strictly on the Python standard library. Optional hardware dependencies (like `pyserial`) must be imported lazily inside their respective adapter modules.

See [docs/ARCHITECTURE.md](./docs/ARCHITECTURE.md) and [docs/DESIGN.md](./docs/DESIGN.md) for full details.

## Code Style

- Python 3.11+ compatible
- Formatter/linter: `ruff` (`line-length = 120`, `target-version = "py311"` as configured in [pyproject.toml](./pyproject.toml))
- Preserve existing comments and docstrings unrelated to your changes.

## Pull Request Checklist

- [ ] `python scripts/check.py` passes with zero errors.
- [ ] New features and bug fixes include unit/integration tests in `tests/`.
- [ ] Pure domain boundary rules remain intact (`ArchitectureTests` passes).
- [ ] Documentation (`README.md`, `docs/DESIGN.md`, `docs/ARCHITECTURE.md`) is updated if behavior, CLI commands, or module boundaries changed.
- [ ] Changes are scoped cleanly and free of personal paths, captures containing sensitive site data, or credentials.
