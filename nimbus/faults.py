import json
from contextlib import contextmanager
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread


class LossyRelay(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        headers = {k: self.headers[k] for k in ("Authorization", "Idempotency-Key", "Content-Type")}
        upstream = HTTPConnection(self.server.target, 8000, timeout=4)
        try:
            upstream.request("POST", "/tickets", body, headers)
            response = upstream.getresponse()
            payload = response.read()
        finally:
            upstream.close()
        if response.status == 201 and self.server.dropped_id is None:
            self.server.dropped_id = json.loads(payload)["ticket_id"]
            self.close_connection = True
            return
        self.send_response(response.status)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


@contextmanager
def lost_response_once(target="127.0.0.1", port=0):
    with HTTPServer(("127.0.0.1", port), LossyRelay) as server:
        server.dropped_id = None
        server.target = target
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()
