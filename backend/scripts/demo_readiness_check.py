"""Read-only HOD demonstration readiness check; no provider or research calls.

Run from backend:
    ..\\.venv\\Scripts\\python.exe scripts\\demo_readiness_check.py
Optionally check an already-running local API only:
    ..\\.venv\\Scripts\\python.exe scripts\\demo_readiness_check.py --api-url http://127.0.0.1:8000
"""
from __future__ import annotations

import argparse
import importlib
import json
import os
from pathlib import Path
import sqlite3
from urllib.error import URLError
from urllib.request import urlopen

ROOT = Path(__file__).resolve().parents[2]
BACKEND = ROOT / "backend"
DB = BACKEND / "blindspot.db"


def result(name: str, status: str, detail: str) -> dict:
    return {"check": name, "status": status, "detail": detail}


def environment_has(name: str) -> bool:
    if os.getenv(name, "").strip():
        return True
    env = ROOT / ".env"
    if not env.exists():
        return False
    return any(line.partition("=")[0].strip() == name and bool(line.partition("=")[2].strip())
               for line in env.read_text(encoding="utf-8").splitlines() if not line.lstrip().startswith("#"))


def check(api_url: str | None = None) -> list[dict]:
    checks: list[dict] = []
    try:
        importlib.import_module("app.main")
        checks.append(result("backend_import", "pass", "FastAPI application imports without starting a server."))
    except Exception as error:
        checks.append(result("backend_import", "fail", f"Import failed: {type(error).__name__}."))
    if not DB.exists():
        checks.append(result("sqlite", "fail", "backend/blindspot.db is missing."))
    else:
        try:
            connection = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
            integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
            revision = connection.execute("SELECT version_num FROM alembic_version").fetchone()
            jobs = connection.execute("SELECT count(*) FROM research_jobs").fetchone()[0]
            active = connection.execute("SELECT count(*) FROM research_jobs WHERE status = 'PROCESSING'").fetchone()[0]
            pdf_rows = connection.execute("SELECT local_path FROM source_documents WHERE local_path IS NOT NULL").fetchall()
            existing_pdfs = sum(Path(row[0]).exists() for row in pdf_rows)
            connection.close()
            checks.append(result("sqlite", "pass" if integrity == "ok" else "fail", f"integrity={integrity}; revision={revision[0] if revision else 'missing'}; jobs={jobs}; active={active}."))
            checks.append(result("saved_pdfs", "pass" if existing_pdfs else "warning", f"{existing_pdfs}/{len(pdf_rows)} stored document paths exist."))
            checks.append(result("active_jobs", "warning" if active else "pass", "No active research job." if not active else f"{active} job(s) are processing; do not interrupt them for a demo."))
        except sqlite3.Error as error:
            checks.append(result("sqlite", "fail", f"Read-only database check failed: {type(error).__name__}."))
    for name in ("GEMINI_API_KEY", "OPENALEX_API_KEY"):
        checks.append(result(name.lower(), "pass" if environment_has(name) else "warning",
                             "Configured (value not displayed)." if environment_has(name) else "Missing or empty."))
    try:
        from app.core.config import load_autonomous_analysis_limits
        limits = load_autonomous_analysis_limits()
        checks.append(result("provider_budget", "pass", f"{limits.analysis_papers} papers, {limits.gap_requests} gap attempts, {limits.cloud_requests} requests, {limits.cloud_output_tokens} output tokens."))
    except Exception as error:
        checks.append(result("provider_budget", "fail", f"Invalid budget configuration: {type(error).__name__}."))
    dist = ROOT / "frontend" / "dist" / "index.html"
    checks.append(result("frontend_build", "pass" if dist.exists() else "warning",
                         "Production index exists." if dist.exists() else "Run npm.cmd run build in frontend before the demo."))
    if api_url:
        try:
            with urlopen(api_url.rstrip("/") + "/api/health", timeout=2) as response:  # nosec B310: local user-supplied endpoint
                healthy = response.status == 200 and json.loads(response.read()).get("status") == "ok"
            checks.append(result("api_health", "pass" if healthy else "fail", "Local /api/health response checked."))
        except (URLError, OSError, ValueError, json.JSONDecodeError):
            checks.append(result("api_health", "warning", "No healthy local API response; start backend or verify the URL."))
    else:
        checks.append(result("api_health", "warning", "Not checked: pass --api-url only for an already-running local backend."))
    return checks


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--api-url", help="Optional already-running local FastAPI URL; no server is started.")
    args = parser.parse_args()
    report = check(args.api_url)
    print(json.dumps({"overall": "fail" if any(row["status"] == "fail" for row in report) else "warning" if any(row["status"] == "warning" for row in report) else "pass", "checks": report}, indent=2))
