"""Serve both spaces through the same web gateway as the desktop package."""

from threading import Thread

from werkzeug.serving import make_server

from comic_frontend import frontend_server
from comic_backend import app as backend


if __name__ == "__main__":
    gateway = make_server(
        frontend_server._resolve_frontend_host(),
        frontend_server._resolve_frontend_port(),
        frontend_server.create_app(),
        threaded=True,
        ssl_context=frontend_server._resolve_ssl_context(),
    )
    Thread(target=gateway.serve_forever, daemon=True, name="frontend").start()
    backend.run_backend_server(host="127.0.0.1", debug=False)
