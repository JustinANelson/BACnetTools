"""Full verification gate: byte-compile, lint (if ruff is installed), run the test suite.

    python scripts/check.py
"""

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ENV = {**os.environ, "PYTHONPATH": str(ROOT / "src")}


def step(name: str, cmd: list[str]) -> bool:
    print(f"\n== {name}: {' '.join(cmd)}")
    ok = subprocess.run(cmd, cwd=ROOT, env=ENV).returncode == 0
    print(f"-- {name}: {'ok' if ok else 'FAILED'}")
    return ok


def main() -> int:
    results = [step("compile", [sys.executable, "-W", "error", "-m", "compileall", "-q", "src", "tests", "scripts"])]
    results.append(step("site data", [sys.executable, "scripts/check_site_data.py"]))
    if importlib.util.find_spec("ruff"):
        results.append(step("lint", [sys.executable, "-m", "ruff", "check", "src", "tests", "scripts"]))
    else:
        print("\n== lint: skipped (pip install ruff to enable)")
    if shutil.which("node"):
        results.append(step("js-syntax", ["node", "--check", "src/bacnet_tools/static/app.js"]))
        results.append(step("js-syntax (job)", ["node", "--check", "src/bacnet_tools/static/job.js"]))
        results.append(step("js-syntax (closeout)", ["node", "--check", "src/bacnet_tools/static/closeout.js"]))
        results.append(step("js-syntax (startup)", ["node", "--check", "src/bacnet_tools/static/startup.js"]))
        results.append(step("js-syntax (balance)", ["node", "--check", "src/bacnet_tools/static/balance.js"]))
        results.append(step("js-syntax (group)", ["node", "--check", "src/bacnet_tools/static/group.js"]))
        results.append(step("js-syntax (vav)", ["node", "--check", "src/bacnet_tools/static/vav.js"]))
        results.append(step("js-syntax (team)", ["node", "--check", "src/bacnet_tools/static/team.js"]))
    else:
        print("\n== js-syntax: skipped (node not installed)")
    results.append(step("tests", [sys.executable, "-I", "-m", "unittest", "discover", "-s", "tests", "-t", "."]))
    return 0 if all(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
