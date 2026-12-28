"""Run the web version on this computer: python dev_server.py, then open http://localhost:3000"""
import json
import os
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

os.environ["LOOKUP_LOCAL_DEV"] = "1"  # there is no Vercel login here; only this computer can connect

from api.lookup import handler as api, ol  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
with open(os.path.join(HERE, "vercel.json"), encoding="utf-8") as f:
    HEADERS = json.load(f)["headers"][0]["headers"]


class Handler(api, SimpleHTTPRequestHandler):
    def __init__(self, *args):
        SimpleHTTPRequestHandler.__init__(self, *args, directory=os.path.join(HERE, "public"))

    def do_GET(self):
        (api if self.path == "/api/lookup" else SimpleHTTPRequestHandler).do_GET(self)

    def do_POST(self):
        if self.path == "/api/lookup" and self.headers.get("Host") in ("localhost:3000", "127.0.0.1:3000"):
            api.do_POST(self)
        else:
            self.send_error(404)

    def end_headers(self):
        for h in HEADERS:
            self.send_header(h["key"], h["value"])
        super().end_headers()


if __name__ == "__main__":
    os.environ["LINZ_KEY"] = ol.load_key()  # LINZ_KEY or key.txt
    print("Open http://localhost:3000 (Ctrl+C to stop)")
    try:
        ThreadingHTTPServer(("127.0.0.1", 3000), Handler).serve_forever()
    except KeyboardInterrupt:
        pass
