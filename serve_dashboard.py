#!/usr/bin/env python3
"""Serve the offline dashboard on http://localhost:8765 (opens a browser tab).
The dashboard also works by double-clicking dashboard/index.html (all data is in dashboard/data.js)."""
import functools, http.server, os, threading, webbrowser

PORT = int(os.environ.get("PORT", 8765))
root = os.path.join(os.path.dirname(os.path.abspath(__file__)), "dashboard")
H = functools.partial(http.server.SimpleHTTPRequestHandler, directory=root)
srv = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), H)
print(f"SetuGrid dashboard: http://localhost:{PORT}  (Ctrl-C to stop)")
threading.Timer(0.6, lambda: webbrowser.open(f"http://localhost:{PORT}")).start()
try:
    srv.serve_forever()
except KeyboardInterrupt:
    pass
