"""Read-only UI smoke on a clean emulator; the only app server is a synthetic loopback fixture."""
import http.server
import json
import re
import subprocess
import threading
import time
import xml.etree.ElementTree as ET

PACKAGE = "com.ftrade.terminal.v133"
ACTIVITY = PACKAGE + "/com.ftrade.app.MainActivity"


def adb(*args):
    return subprocess.check_output(("adb", *args), text=True)


def dump():
    adb("shell", "uiautomator", "dump", "/sdcard/ftrade-local-ui.xml")
    return ET.fromstring(adb("exec-out", "cat", "/sdcard/ftrade-local-ui.xml"))


def wait_text(text, timeout=60):
    until = time.monotonic() + timeout
    while time.monotonic() < until:
        try:
            root = dump()
            for node in root.iter("node"):
                if text in (node.attrib.get("text", ""), node.attrib.get("content-desc", "")):
                    print("verified screen:", text, flush=True)
                    return node
        except (subprocess.CalledProcessError, ET.ParseError):
            pass
        time.sleep(2)
    raise AssertionError("UI text missing: " + text)


def tap(text):
    node = wait_text(text)
    x1, y1, x2, y2 = map(int, re.findall(r"\d+", node.attrib["bounds"]))
    adb("shell", "input", "tap", str((x1+x2)//2), str((y1+y2)//2))


def start():
    adb("shell", "am", "force-stop", PACKAGE)
    output = adb("shell", "am", "start", "-W", "-n", ACTIVITY)
    assert "Error" not in output, output


class Fixture(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        body = {
            "/health": {"status": "ok", "version": "2.1.0", "live_trading_enabled": False},
            "/paper/status": {"cash_usdt": 1000, "positions": [], "recent_trades": [], "auto_enabled": False},
            "/agents/status": {"agents": [], "strategies": [], "bots": [], "managers": []},
            "/learning/status": {"strategies": [], "runs": [], "generation": 0},
            "/paper/equity": {"points": []},
            "/market/top": {"items": [{"symbol":"FIXTUREUSDT","price":1,"quote_volume_usdt":1,"change_24h_pct":1}]},
        }.get(self.path, {})
        payload = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


if __name__ == "__main__":
    start()
    wait_text("CANLI HESAP DEVRE DIŞI")
    wait_text("Güncel bakiye bilinmiyor")
    wait_text("ÇEVRİMDIŞI")
    tap("ANALİZ")
    wait_text("MOTOR ÇEVRİMDIŞI")
    wait_text("CANLI HESAP DEVRE DIŞI")
    tap("PORTFÖY")
    wait_text("CANLI HESAP DEVRE DIŞI")
    with http.server.ThreadingHTTPServer(("127.0.0.1", 8000), Fixture) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            adb("reverse", "tcp:8000", "tcp:8000")
            start()
            wait_text("BAĞLI", timeout=90)
            wait_text("CANLI HESAP DEVRE DIŞI")
            wait_text("Termux bağlantısı hazır. Yalnız sanal işlemler yapılabilir.")
            print("offline and synthetic local-server UI checks passed")
        finally:
            adb("reverse", "--remove", "tcp:8000")
            server.shutdown()
