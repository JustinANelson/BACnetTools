# BACnetTools Guidelines & Standards

## Project Mission
Full BACnet/IP (Annex J BVLC/UDP) and BACnet MS/TP (RS-485) tooling suite: capture, analyze, compare, live monitor, and active virtual/client device operations.

## Architectural Mandates
1. **Explicit Domain Invariants**: Core state transitions and business rules must be enforced in pure, deterministic domain modules rather than scattered across UI or transport layers.
2. **Strict Module Decoupling**: Keep core simulation/domain logic decoupled from I/O, persistence, network transport, and visualization layers.
3. **Deterministic Execution**: State updates, simulation ticks, and calculations must produce deterministic, reproducible results. Prefer seeded RNG when randomness is required.
4. **Phase-Driven Test Coverage**: Every roadmap phase and bug fix must be backed by unit and integration tests before moving to the next phase.
5. **Maintain Documentation Integrity**: Keep `docs/DESIGN.md` and `docs/ARCHITECTURE.md` synchronized as phases are completed. Preserve existing comments and docstrings unrelated to active edits.

## Build, Verification & Quality Commands
- **Full Verification Gate**: `python scripts/check.py` (byte-compile, ruff if installed, full test suite)
- **Run Unit Tests**: `$env:PYTHONPATH="src"; python -m unittest discover -s tests -t .` (bash: `PYTHONPATH=src python -m unittest discover -s tests -t .`)
- **Build Project**: none needed; pure-Python, standard library only (`pyserial` is optional, live MS/TP serial capture only)
- **Run the tool**: `$env:PYTHONPATH="src"; python -m bacnet_tools --help`

## Environment & CLI Tooling on PATH
The local Windows environment includes standard Unix, AST, and process utilities on `PATH` (`C:\Users\jnels\.local\bin`):
- **Code & AST Search**: `rg` (ripgrep), `fd`, `ast-grep` (`sg`), `jq`, `tree`
- **Process & Port Management**: `pkill`, `pgrep`, `killall`, `lsof` (e.g., `lsof -i :3000`, `lsof -ti :3000`), `fuser` (e.g., `fuser -k 3000/tcp`)
- **POSIX Text & File Utilities**: `grep`, `sed`, `awk`, `head`, `tail`, `wc`, `xargs`, `touch`, `which`, `patch`, `cut`, `tr`, `uniq`, `tee`, `realpath`, `sh`, `bash`
