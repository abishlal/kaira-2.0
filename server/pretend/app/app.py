"""One small app for the pretend server. KIND says what it is, VERSION and BROKEN come with its image.

Like real apps, a newer version changes the database at its first start, and an older one refuses a database that is newer than
itself. So a new version that doesn't work can only be undone together with the database.
"""

import http.server
import os
import signal
import sqlite3
import sys
import threading
import time
import urllib.request

KIND, VERSION, BROKEN = os.environ.get("KIND", "site"), os.environ["VERSION"], os.environ["BROKEN"]
NUMBER = int("".join(f"{int(n):03}" for n in VERSION.lstrip("v").split(".")) if VERSION != "latest" else 0)
READY = "/tmp/ready"


def database():
    if KIND == "vault":
        db = sqlite3.connect("/data/db.sqlite3", isolation_level=None)
        db.execute("PRAGMA journal_mode=WAL")
        return db.execute
    import pg8000.native
    db = pg8000.native.Connection("photos", host="database", password=os.environ["DB_PASSWORD"], database="photos")
    return lambda text: db.run(text)


def rows(answer) -> list:
    return [tuple(r) for r in answer]


def migrate() -> None:
    for _ in range(30):
        try:
            run = database()
            break
        except Exception as e:
            print("no database yet:", type(e).__name__)
            time.sleep(1)
    run("CREATE TABLE IF NOT EXISTS version (n BIGINT)")
    run("CREATE TABLE IF NOT EXISTS things (name TEXT)")
    if (had := rows(run("SELECT coalesce(max(n), 0) FROM version"))[0][0]) > NUMBER:
        sys.exit(f"this database belongs to a newer version ({had}) than mine ({NUMBER})")
    if had < NUMBER:
        run(f"INSERT INTO version VALUES ({NUMBER})")
        run(f"CREATE TABLE IF NOT EXISTS new_in_{NUMBER} (x TEXT)")
    if not rows(run("SELECT count(*) FROM things"))[0][0]:
        run("INSERT INTO things VALUES ('the first thing')")


class Page(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        if wrong := self.path == "/wrong":   # as if somebody had typed in a wrong password
            print("wrong password", flush=True)
        self.send_response(500 if BROKEN == "error" else 401 if wrong else 200)
        self.end_headers()
        self.wfile.write(f"{KIND} {VERSION} {os.environ.get('ADMIN_TOKEN', '')}\n".encode())

    def log_message(self, *_):
        pass


if len(sys.argv) > 1:   # the health check
    if BROKEN == "unhealthy" or not os.path.exists(READY):
        sys.exit(1)
    if KIND in ("site", "vault", "photos"):
        urllib.request.urlopen("http://127.0.0.1:8000", timeout=2)
    sys.exit(0)

print(f"{KIND} {VERSION} starts")
if KIND != "tunnel":   # some real programs don't listen to this either
    signal.signal(signal.SIGTERM, lambda *_: os._exit(0))
time.sleep(int(os.environ.get("SLOW", 0)))   # like an app that needs long to get ready. Until then its health check fails
if KIND in ("vault", "photos"):
    migrate()
if BROKEN == "exit":
    sys.exit("this version is broken")
if BROKEN == "later":
    threading.Timer(12, lambda: os._exit(3)).start()
open(READY, "w").close()
if KIND in ("site", "vault", "photos") and BROKEN != "silent":
    http.server.ThreadingHTTPServer(("", 8000), Page).serve_forever()
while True:
    time.sleep(60)
