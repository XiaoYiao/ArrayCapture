"""Launch the local CV610 workspace, or open an already running instance."""

import argparse
import http.client
import json
import sys
import threading
import time
import webbrowser
from pathlib import Path

if not getattr(sys, "frozen", False):
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import uvicorn

from backend.actioncam.cv610.capture import BASE
from backend.actioncam.cv610.standalone import app


def running(port):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1)
    try:
        conn.request("GET", "/api/v2/cv610/state")
        res = conn.getresponse()
        return res.status == 200 and json.loads(res.read()).get("adapter") == "cv610"
    except (OSError, ValueError, http.client.HTTPException):
        return False
    finally:
        conn.close()


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--port", type=int, default=8785)
    p.add_argument("--no-browser", action="store_true")
    args = p.parse_args()
    url = f"http://127.0.0.1:{args.port}/?cv610=1&standalone=1"
    if not (BASE / "frontend/dist/index.html").is_file():
        raise SystemExit("Build frontend/dist before starting Action Console.")
    if running(args.port):
        if not args.no_browser:
            webbrowser.open(url)
        return
    print("Action Console · CV610", url, flush=True)
    print("请在拍摄和归档期间保持此窗口运行。结束后按 Ctrl+C 退出。", flush=True)
    if not args.no_browser:

        def browse():
            for _ in range(60):
                if running(args.port):
                    webbrowser.open(url)
                    break
                time.sleep(0.15)

        threading.Thread(target=browse, daemon=True).start()
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=args.port,
        access_log=False,
        ws="none",
        loop="asyncio",
        http="h11",
    )

    app.state.server = uvicorn.Server(config)
    app.state.server.run()


if __name__ == "__main__":
    main()
