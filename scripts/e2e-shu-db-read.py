#!/usr/bin/env python3
"""Host-side read-only SQLite query endpoint for the dual-QEMU e2e.

The e2e driver runs inside the Docker container and treats the Shu DB as
server truth. Reading that file across the Docker Desktop bind mount is not
safe while the server writes: WAL's shared-memory index does not propagate
commits, and DELETE journaling rewrites pages in place, so a container-side
reader can observe a torn snapshot ("database disk image is malformed").

Host-side reads share the writer's kernel and locking domain, so they are
consistent. The container reaches this endpoint via ``host.docker.internal``.
The endpoint is token-gated (per-run secret), SELECT/WITH-only, and opens the
database read-only; it is a test harness, not a production service.
"""
from __future__ import annotations

import hmac
import json
import os
import sqlite3
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


def read_only_sql(sql: object) -> bool:
    if not isinstance(sql, str) or not sql or len(sql) > 65536:
        return False
    body = sql.strip()
    if body.endswith(";"):
        body = body[:-1].rstrip()
    if not body or ";" in body:  # one statement, no statement chaining
        return False
    lowered = body.lower()
    return lowered.startswith(("select ", "select\n", "select\t", "with "))


class _Handler(BaseHTTPRequestHandler):
    token = ""
    db_path = ""

    def do_POST(self) -> None:  # noqa: N802 (http.server API)
        if self.path != "/query" or not hmac.compare_digest(
                self.headers.get("X-E2E-Token", ""), self.token):
            self.send_error(403)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            if not 0 < length <= 65536:
                raise ValueError("bad length")
            body = json.loads(self.rfile.read(length))
            sql = body["sql"]
            args = body.get("args") or []
            if not read_only_sql(sql) or not isinstance(args, list):
                raise ValueError("bad query")
        except (ValueError, KeyError, TypeError):
            self.send_error(400)
            return
        try:
            uri = "file:" + self.db_path + "?mode=ro"
            db = sqlite3.connect(uri, uri=True, timeout=10)
            try:
                db.row_factory = sqlite3.Row
                rows = [dict(row) for row in db.execute(sql, args)]
            finally:
                db.close()
        except sqlite3.Error:
            # Transient (e.g. busy during a commit) or genuinely unreadable;
            # the driver retries 503 briefly and then fails loudly.
            self.send_error(503)
            return
        data = json.dumps(rows, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args) -> None:  # silence per-request logging
        return


def main() -> int:
    _Handler.token = os.environ["SHU_DB_READ_TOKEN"]
    _Handler.db_path = os.environ["SHU_DB_PATH"]
    server = ThreadingHTTPServer(("0.0.0.0", 0), _Handler)
    # The e2e shell reads this line to learn the ephemeral port.
    print(server.server_address[1], flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
