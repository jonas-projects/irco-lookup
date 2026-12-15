"""Start IRCO lookup on this computer.

    python localapp/run.py        (or double-click "Start IRCO tools.bat")

Serves http://127.0.0.1:8765, reachable from this computer only, and opens it
in the browser. The Boostlingo login comes from the project's .env file
(BOOSTLINGO_EMAIL, BOOSTLINGO_PASSWORD). Close the window to stop it.
If it's already running, this just opens the browser.
"""

import os
import socket
import sys
import threading
import time
import webbrowser
from pathlib import Path

from dotenv import load_dotenv

HERE = Path(__file__).resolve().parent
HOST, PORT = "127.0.0.1", int(os.environ.get("IRCO_TOOLS_PORT", "8765"))
URL = f"http://{HOST}:{PORT}/"


def main() -> None:
    with socket.socket() as s:
        s.settimeout(0.5)
        if s.connect_ex((HOST, PORT)) == 0:
            print(f"IRCO lookup is already running. Opening {URL}")
            webbrowser.open(URL)
            return

    load_dotenv(HERE.parent / ".env")
    sys.path.insert(0, str(HERE))
    import app as lookup_app  # noqa: E402  (needs the settings above)
    from waitress import serve

    if not os.environ.get("BOOSTLINGO_EMAIL") or not os.environ.get("BOOSTLINGO_PASSWORD"):
        print("Warning: BOOSTLINGO_EMAIL / BOOSTLINGO_PASSWORD are missing from .env; lookups will fail.")
    if not os.environ.get("IRCO_TOOLS_NO_BROWSER"):
        threading.Thread(target=lambda: (time.sleep(1.5), webbrowser.open(URL)), daemon=True).start()
    application = lookup_app.create_app()
    lookup_app.start_jobs()   # the timers: queued broadcasts, groups, the HealthTrio keep-alive, the mail check
    print(f"IRCO lookup is running at {URL}  (close this window to stop it)")
    serve(application, host=HOST, port=PORT, threads=4, ident=None)


if __name__ == "__main__":
    main()
