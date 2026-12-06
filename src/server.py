"""Temporary infrastructure stub. Replace with the team's application."""
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


PAGE = """<!doctype html>
<html lang="ru">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>Генератор резюме</title></head>
<body>
  <main>
    <h1>Генератор резюме</h1>
    <p>Это временная заглушка. Генерация резюме пока не реализована.</p>
    <form>
      <p><label>Имя <input name="name" type="text" disabled></label></p>
      <p><label>О себе <textarea name="about" disabled></textarea></label></p>
      <button type="button" disabled>Создать резюме</button>
    </form>
  </main>
</body>
</html>"""


class Handler(BaseHTTPRequestHandler):
    def respond(self, status, data):
        body = json.dumps(data).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path in ("/healthz", "/readyz"):
            self.respond(200, {"status": "ok"})
        elif self.path == "/":
            body = PAGE.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        else:
            self.respond(404, {"error": "not_found"})

    def do_POST(self):
        if self.path == "/api/v1/resumes":
            self.respond(501, {"error": "not_implemented"})
        else:
            self.respond(404, {"error": "not_found"})


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", int(os.environ.get("PORT", "8080"))), Handler).serve_forever()
