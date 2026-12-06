import argparse
import json
import sqlite3
from contextlib import closing, contextmanager
from http.client import HTTPConnection, RemoteDisconnected
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread

from source.service import RadioRequestHandler, create_server


HOST = "127.0.0.1"


class Health:
    def do_GET(self):
        if self.path != "/health":
            return super().do_GET()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")


class RadioHandler(Health, RadioRequestHandler):
    pass


class DeskHandler(Health, BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/health":
            return super().do_GET()
        self.send_error(404)

    def do_POST(self):
        self.send_error(404)


def open_service(role, directory, port):
    if role == "radio":
        server = create_server(directory, port)
        server.RequestHandlerClass = RadioHandler
        return server
    workspace = Path(directory)
    workspace.mkdir(parents=True, exist_ok=True)
    database = workspace / "desk.sqlite3"
    with closing(sqlite3.connect(database)) as db:
        db.execute("PRAGMA user_version").fetchone()
    server = ThreadingHTTPServer((HOST, port), DeskHandler)
    server.database = database
    return server


@contextmanager
def background(server):
    with server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05})
        thread.start()
        try:
            yield server
        finally:
            server.shutdown()
            thread.join()


def relay(port, *, before=None, after=None):
    class RelayHandler(BaseHTTPRequestHandler):
        def forward(self):
            data = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            if before is not None and not before(self.command, self.path, data):
                self.close_connection = True
                return
            content_type = self.headers.get("Content-Type")
            headers = {"Content-Type": content_type} if content_type else {}
            try:
                with closing(HTTPConnection(HOST, port, timeout=5)) as peer:
                    peer.request(self.command, self.path, data or None, headers)
                    response = peer.getresponse()
                    status = response.status
                    content_type = response.getheader("Content-Type")
                    body = response.read()
            except OSError:
                self.close_connection = True
                return
            if after is not None and not after(self.command, self.path, status, body):
                self.close_connection = True
                return
            self.send_response(status)
            if content_type is not None:
                self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        do_GET = forward
        do_POST = forward

    return background(ThreadingHTTPServer((HOST, 0), RelayHandler))


def request(port, method, path, payload=None):
    body = json.dumps(payload).encode("utf-8") if payload is not None else None
    with closing(HTTPConnection(HOST, port, timeout=5)) as client:
        client.request(method, path, body, {"Content-Type": "application/json"})
        response = client.getresponse()
        return response.status, json.loads(response.read())


def require_drop(port, arguments):
    try:
        request(port, "POST", "/tick", arguments)
    except RemoteDisconnected:
        return
    raise AssertionError("the relay delivered a reply instead of dropping it")


def check_link():
    captured = []

    def drop_reply(method, path, status, body):
        captured.append((status, json.loads(body)))
        return False

    with TemporaryDirectory(prefix="radio-links-") as directory:
        radio_dir = Path(directory) / "radio"
        desk_dir = Path(directory) / "desk"
        with background(open_service("radio", radio_dir, 0)) as radio:
            with background(open_service("desk", desk_dir, 0)) as desk:
                assert request(desk.server_port, "GET", "/health") == (200, {})
                assert desk.database.is_file()
            port = radio.server_port
            assert request(port, "GET", "/health") == (200, {})
            assert request(port, "POST", "/program", {"program_id": "P", "delay": 0})[0] == 200
            frame = {"program_id": "P", "source_sequence": 1, "sample": "采访甲"}
            assert request(port, "POST", "/ingest", frame)[0] == 200
            arguments = {"program_id": "P", "delivery_id": "D1"}
            feed_path = "/feed?program_id=P&first=1"
            with relay(port, before=lambda *_: False) as link:
                require_drop(link.server_port, arguments)
            assert request(port, "GET", feed_path) == (200, {"entries": []})
            with relay(port, after=drop_reply) as link:
                require_drop(link.server_port, arguments)
            assert len(captured) == 1 and captured[0][0] == 200
            assert captured[0][1]["status"] == "played"
        with background(open_service("radio", radio_dir, 0)) as reopened:
            port = reopened.server_port
            assert request(port, "POST", "/tick", arguments) == captured[0]
            status, feed = request(port, "GET", feed_path)
            assert status == 200 and len(feed["entries"]) == 1
            assert feed["entries"][0]["sample"] == frame["sample"]
    print("V1_HTTP_LINK_CHECK_OK")


def main(argv=None):
    parser = argparse.ArgumentParser(description="Run local radio service and link fixtures")
    parser.add_argument("role", choices=("radio", "desk", "check-link"))
    parser.add_argument("--host", default=HOST, choices=(HOST,))
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--workspace", default=".radio")
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("port must be from 0 to 65535")
    if args.role == "check-link":
        check_link()
        return 0
    with open_service(args.role, args.workspace, args.port) as server:
        print(f"Listening on {HOST}:{server.server_port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
