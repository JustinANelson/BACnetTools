---
name: verification-and-tooling
description: Instructions for running static analysis, typechecking, dead-code detection, architecture validation, unit tests, and process cleanup in BACnetTools.
---

# Verification & Tooling Skill

## Quality Gate Commands
Run the unified check before finishing any feature or refactor:
```powershell
python scripts/check.py
```

## Individual Diagnostic Tools
- **Tests**: `$env:PYTHONPATH="src"; python -m unittest discover -s tests -t .`
- **Architecture rules**: `tests/test_integration.py::ArchitectureTests` (domain modules may not import I/O, clocks, or adapters)

## Process & Port Cleanup
If a background dev server or test worker hangs on a port:
```powershell
lsof -i :8765
fuser -k 8765/tcp
```
