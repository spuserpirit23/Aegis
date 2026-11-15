"""The built-in web client: static serving at /ui/ (no token for the page,
host check kept, traversal blocked), same-origin API access, and the page's
asset references staying real."""
import http.client
import re
import threading
from pathlib import Path

import pytest

from aegis_bridge import WEB_UI_DIR, create_server, resolve_web_file
from tests.fakes import offline_planner

ROOT = Path(__file__).resolve().parent.parent


# ------------------------------------------------------------ path resolution

def test_resolve_web_file_serves_only_known_files_inside_web_ui():
    assert resolve_web_file("index.html") == (WEB_UI_DIR / "index.html").resolve()
    assert resolve_web_file("") == (WEB_UI_DIR / "index.html").resolve()      # /ui/
    assert resolve_web_file("assets/avatar.png").name == "avatar.png"
    assert resolve_web_file("../aegis_bridge.py") is None                     # traversal
    assert resolve_web_file("../.env") is None
    assert resolve_web_file("..") is None                                     # a directory
    assert resolve_web_file("nope.html") is None                              # missing
    assert resolve_web_file("%2e%2e/aegis_bridge.py") is None                 # literal, not a file


def test_index_references_only_files_that_exist():
    html = (WEB_UI_DIR / "index.html").read_text(encoding="utf-8")
    refs = re.findall(r'(?:src|href)="([^"]+)"', html)
    local = [r for r in refs if not r.startswith(("http", "data:", "#"))]
    assert local, "expected at least the avatar reference"
    for ref in local:
        assert resolve_web_file(ref) is not None, f"index.html references missing {ref}"


# ------------------------------------------------------------ live bridge

@pytest.fixture
def server(tmp_path):
    planner = offline_planner(str(tmp_path / "m.json"))
    srv = create_server(planner, port=0, token_file=tmp_path / "token")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv
    srv.shutdown()
    srv.server_close()


def fetch(srv, raw_path, headers=None):
    """http.client sends the path verbatim: no client-side '..' cleanup."""
    conn = http.client.HTTPConnection("127.0.0.1", srv.bridge.port, timeout=5)
    try:
        conn.request("GET", raw_path, headers=headers or {})
        r = conn.getresponse()
        return r.status, dict(r.getheaders()), r.read()
    finally:
        conn.close()


def test_root_and_ui_redirect_to_the_ui_folder(server):
    for path in ("/", "/ui"):
        status, headers, _ = fetch(server, path)
        assert (status, headers.get("Location")) == (302, "/ui/")


def test_page_and_assets_are_served_without_a_token(server):
    status, headers, body = fetch(server, "/ui/")
    assert status == 200 and headers["Content-Type"].startswith("text/html")
    text = body.decode("utf-8")
    assert "AEGIS" in text and "/listen_status" in text      # it is the real client
    status, headers, body = fetch(server, "/ui/assets/avatar.png")
    assert status == 200 and headers["Content-Type"] == "image/png" and body[:4] == b"\x89PNG"


def test_static_misses_and_traversal_are_404(server):
    for path in ("/ui/nope.html", "/ui/../aegis_bridge.py", "/ui/%2e%2e/.env",
                 "/ui/..%5c..%5c.env"):
        status, _, _ = fetch(server, path)
        assert status == 404, path


def test_static_still_enforces_the_host_check(server):
    status, _, _ = fetch(server, "/ui/", headers={"Host": "evil.example"})
    assert status == 403


def test_apis_still_need_the_token_and_self_origin_is_allowed(server):
    token = server.bridge.token
    self_origin = f"http://127.0.0.1:{server.bridge.port}"
    assert fetch(server, "/state")[0] == 401                                  # page ok, API locked
    status, _, _ = fetch(server, "/state", headers={"Authorization": f"Bearer {token}",
                                                    "Origin": self_origin})
    assert status == 200       # the web client's own fetches carry this Origin
    status, _, _ = fetch(server, "/state", headers={"Authorization": f"Bearer {token}",
                                                    "Origin": "http://evil.example"})
    assert status == 403       # other origins stay blocked
