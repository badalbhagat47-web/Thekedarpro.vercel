"""
Local / Docker / Render Production HTTP Server for THEKEDAR PRO.
Serves static frontend assets safely (blocking *.db, *.bak, *.exe, .env*, api/, backups/)
and routes all /api/* requests to `api.index.handler`.
"""
import mimetypes
import os
from http.server import ThreadingHTTPServer

from api.index import handler as ApiHandler

ROOT_DIR = os.path.dirname(os.path.abspath(__file__))

ALLOWED_STATIC_PREFIXES = ("/css/", "/js/", "/brand/", "/public/")
BLOCKED_EXTENSIONS = (".db", ".bak", ".exe", ".py", ".pyc", ".env", ".sql", ".sqlite", ".sqlite3")


class ThekedarServerHandler(ApiHandler):
    def do_GET(self) -> None:
        clean_path = self.path.split("?", 1)[0]
        if clean_path.startswith("/api/"):
            super().do_GET()
            return

        if clean_path in ("/", "/index.html"):
            target = os.path.join(ROOT_DIR, "index.html")
        elif clean_path.startswith(ALLOWED_STATIC_PREFIXES) and ".." not in clean_path:
            if clean_path.lower().endswith(BLOCKED_EXTENSIONS):
                self.send_error(403, "Forbidden")
                return
            target = os.path.join(ROOT_DIR, clean_path.lstrip("/").replace("/", os.sep))
        else:
            self.send_error(404, "Not Found")
            return

        if not os.path.isfile(target):
            self.send_error(404, "Not Found")
            return

        mime, _ = mimetypes.guess_type(target)
        self.send_response(200)
        self.send_header("Content-Type", mime or "application/octet-stream")
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        with open(target, "rb") as f:
            self.wfile.write(f.read())


def run_server() -> None:
    port = int(os.environ.get("PORT", "8000"))
    server = ThreadingHTTPServer(("0.0.0.0", port), ThekedarServerHandler)
    print(f"THEKEDAR PRO Server running at http://localhost:{port}")
    server.serve_forever()


if __name__ == "__main__":
    run_server()
