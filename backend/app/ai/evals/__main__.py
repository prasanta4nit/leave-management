"""python -m app.ai.evals [--brain rules|claude] [--case ID] [--json report.json]

Runs against a throwaway SQLite database (seeded fresh for every case) unless --use-env-db is
given, so it never touches your LeaveDesk data.
"""

import os
import sys
import tempfile

if "--use-env-db" not in sys.argv:
    _tmp = tempfile.mkdtemp(prefix="leavedesk-eval-")
    os.environ["DATABASE_URL"] = f"sqlite:///{_tmp}/eval.db"
    os.environ["AI_STORE_URL"] = f"sqlite:///{_tmp}/eval_ai.db"
os.environ["AUTH_MODE"] = "dev"
os.environ["EMAIL_ENABLED"] = "false"
os.environ.setdefault("AI_FAULT_INJECTION", "")

from .runner import cli  # noqa: E402

cli()
