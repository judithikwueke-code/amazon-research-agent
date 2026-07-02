"""
Research Agent Dashboard — stdlib HTTP server, zero extra dependencies.

Run:   python ui/app.py
Open:  http://localhost:5000

Uses sqlite3 (stdlib) to query the database directly so the dashboard
works without Flask or any additional packages beyond what the pipeline
already requires.
"""
import json
import os
import sqlite3
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import urlparse

PROJECT_ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

DB_PATH = PROJECT_ROOT / "data" / "research.db"
REPORTS_DIR = PROJECT_ROOT / "outputs" / "reports"
INDEX_HTML = Path(__file__).parent / "templates" / "index.html"

HOST = os.environ.get("DASHBOARD_HOST", "127.0.0.1")
PORT = int(os.environ.get("DASHBOARD_PORT", "5000"))

STATUSES = ["new", "enriched", "profiled", "assessed", "decided", "shortlisted", "rejected"]


# ---------------------------------------------------------------------------
# Database helpers (sqlite3, no sqlite-utils needed here)
# ---------------------------------------------------------------------------

def _conn():
    if not DB_PATH.exists():
        return None
    c = sqlite3.connect(str(DB_PATH))
    c.row_factory = sqlite3.Row
    return c


def _get_stats() -> dict:
    result = {s: 0 for s in STATUSES}
    c = _conn()
    if not c:
        return result
    try:
        cur = c.cursor()
        for s in STATUSES:
            cur.execute("SELECT COUNT(*) FROM candidates WHERE status = ?", [s])
            row = cur.fetchone()
            result[s] = row[0] if row else 0
    except Exception:
        pass
    finally:
        c.close()
    return result


def _get_shortlist() -> list:
    c = _conn()
    if not c:
        return []
    try:
        cur = c.cursor()
        cur.execute("""
            SELECT
                s.rank, s.asin, s.composite_score, s.strategy,
                substr(s.added_at, 1, 19) AS added_at,
                COALESCE(e.title, '') AS title,
                COALESCE(e.brand, '') AS brand,
                COALESCE(e.category_path, '') AS category_path,
                e.review_count, e.ip_review_required,
                p.sale_price, p.net_margin_low, p.net_margin_midpoint,
                p.net_margin_high, p.cogs_estimated, p.below_margin_threshold,
                COALESCE(r.verdict, '') AS verdict,
                r.composite_risk_score,
                d.capital_range_low, d.capital_range_high,
                COALESCE(d.rationale, '') AS rationale
            FROM shortlist s
            LEFT JOIN enrichment_data e ON s.asin = e.asin
            LEFT JOIN profitability p ON s.asin = p.asin
            LEFT JOIN risk_assessments r ON s.asin = r.asin
            LEFT JOIN strategy_decisions d ON s.asin = d.asin
            ORDER BY s.rank
        """)
        return [dict(row) for row in cur.fetchall()]
    except Exception:
        return []
    finally:
        c.close()


def _get_candidates() -> list:
    c = _conn()
    if not c:
        return []
    try:
        cur = c.cursor()
        cur.execute("""
            SELECT
                c.asin, c.marketplace, c.status, c.source,
                COALESCE(c.rejection_reason, '') AS rejection_reason,
                substr(c.inserted_at, 1, 19) AS inserted_at,
                substr(c.updated_at, 1, 19) AS updated_at,
                COALESCE(e.title, '') AS title
            FROM candidates c
            LEFT JOIN enrichment_data e ON c.asin = e.asin
            ORDER BY c.inserted_at DESC
        """)
        return [dict(row) for row in cur.fetchall()]
    except Exception:
        return []
    finally:
        c.close()


def _get_reports() -> list:
    if not REPORTS_DIR.exists():
        return []
    dirs = sorted(
        [d.name for d in REPORTS_DIR.iterdir() if d.is_dir()],
        reverse=True,
    )
    return dirs


# ---------------------------------------------------------------------------
# HTTP handler
# ---------------------------------------------------------------------------

class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        path = urlparse(self.path).path

        if path in ("/", "/index.html"):
            self._file(INDEX_HTML, "text/html; charset=utf-8")
        elif path == "/api/stats":
            self._json(_get_stats())
        elif path == "/api/shortlist":
            self._json(_get_shortlist())
        elif path == "/api/candidates":
            self._json(_get_candidates())
        elif path == "/api/reports":
            self._json(_get_reports())
        elif path.startswith("/api/reports/") and path.endswith("/md"):
            parts = path.split("/")
            if len(parts) >= 5:
                ts = "".join(c for c in parts[-2] if c.isalnum() or c in "-_")
                self._report_md(ts)
            else:
                self._send(404, b"Not found", "text/plain")
        else:
            self._send(404, b"Not found", "text/plain")

    def _json(self, data):
        body = json.dumps(data, default=str).encode()
        self._send(200, body, "application/json")

    def _file(self, path: Path, content_type: str):
        if not path.exists():
            self._send(404, b"File not found", "text/plain")
            return
        self._send(200, path.read_bytes(), content_type)

    def _report_md(self, ts: str):
        md = REPORTS_DIR / ts / "shortlist.md"
        if not md.exists():
            self._send(404, b"Report not found", "text/plain")
            return
        self._send(200, md.read_bytes(), "text/plain; charset=utf-8")

    def _send(self, code: int, body: bytes, content_type: str):
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        print(f"  {self.address_string()} {args[0]}")


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    db_ok = DB_PATH.exists()
    print(f"Research Agent Dashboard")
    print(f"  DB:      {DB_PATH} {'✓' if db_ok else '(not yet created)'}")
    print(f"  Reports: {REPORTS_DIR}")
    print(f"  Server:  http://{HOST}:{PORT}")
    print()
    server = HTTPServer((HOST, PORT), Handler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
