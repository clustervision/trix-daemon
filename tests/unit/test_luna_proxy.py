#!/usr/bin/env python3
# This code is part of the TrinityX software suite
# Copyright (C) 2026  ClusterVision Solutions b.v.
#
# This program is free software: you can redistribute it and/or modify
# it under the terms of the GNU General Public License as published by
# the Free Software Foundation, either version 3 of the License, or
# (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
# GNU General Public License for more details.
#
# You should have received a copy of the GNU General Public License
# along with this program.  If not, see <https://www.gnu.org/licenses/>

"""
trixd's own calls to Luna, under an environment that names a proxy.

Luna is the controller's own daemon: a proxy named in the environment for the mirrors a
build reads must never be asked to carry a call to it.
"""

import http.server
import socket
import threading

import pytest
import requests

from tests.unit.test_integrations import Answer, Session
from trixd.plugins.luna import config as luna_config
from trixd.plugins.luna import credentials
from trixd.plugins.luna.client import LunaClient


@pytest.fixture
def luna_ini(tmp_path, monkeypatch):
    """
    A luna.ini whose Luna answers on luna.test, followed by this process.
    """
    path = tmp_path / "luna.ini"
    path.write_text("[API]\nENDPOINT = luna.test:7050\nPROTOCOL = https\n", encoding="utf-8")
    monkeypatch.setenv("TRIXD_LUNA_INI", str(path))
    return str(path)


def _dead_proxy(monkeypatch) -> None:
    """
    An environment whose proxy accepts nothing, and no no_proxy.
    """
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    for name in ("http_proxy", "https_proxy", "HTTP_PROXY", "HTTPS_PROXY"):
        monkeypatch.setenv(name, f"http://127.0.0.1:{port}")
    for name in ("no_proxy", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def local_luna():
    """
    A server on this host that answers every GET with an empty JSON object.
    """
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *args) -> None:
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_address[1]}/"
    server.shutdown()
    server.server_close()
    thread.join(5)


def test_requests_goes_to_the_proxy_unless_the_call_exempts_the_host(monkeypatch, local_luna):
    """
    The premise, with the real library: a proxy in the environment takes the call, and the
    argument the Luna calls pass is the one that stops it.
    """
    _dead_proxy(monkeypatch)
    with pytest.raises(requests.exceptions.ProxyError):
        requests.get(local_luna, timeout=5)
    assert requests.get(local_luna, timeout=5, proxies={"no_proxy": "127.0.0.1"}).status_code == 200


def test_a_call_to_luna_exempts_luna_from_the_proxy(luna_ini, monkeypatch):
    """
    Every request the client makes names Luna's host as exempt.
    """
    monkeypatch.setattr(credentials, "get_token", lambda renew=False: "token")
    client = LunaClient()
    client.session = Session(Answer(200, {"config": {}}))
    client.request("GET", "config/node")
    (_, url, kwargs), = client.session.calls
    assert url == "https://luna.test:7050/config/node"
    assert kwargs.get("proxies") == {"no_proxy": "luna.test"}


def test_the_token_request_exempts_the_host_it_goes_to(luna_ini, monkeypatch):
    """
    The sign-in goes to the address it is given, which is not always the one luna.ini names.
    """
    calls = []
    monkeypatch.setattr(credentials.requests, "post",
                        lambda url, **kwargs: calls.append((url, kwargs)) or Answer(200, {"token": "t"}))
    credentials._sign_in("admin", "pw", base="https://front.test:7050")
    credentials._sign_in("admin", "pw")
    assert [(url, kwargs.get("proxies")) for url, kwargs in calls] == [
        ("https://front.test:7050/token", {"no_proxy": "front.test"}),
        ("https://luna.test:7050/token", {"no_proxy": "luna.test"})]


def test_the_environment_of_a_process_that_calls_luna_exempts_it(luna_ini):
    """
    Luna's host is added after what no_proxy already holds, once, in both spellings.
    """
    assert luna_config.exempt_from_proxy({"no_proxy": ".cluster", "NO_PROXY": "luna.test,other"}) == {
        "no_proxy": ".cluster,luna.test", "NO_PROXY": "luna.test,other"}
    assert luna_config.exempt_from_proxy({}) == {"no_proxy": "luna.test", "NO_PROXY": "luna.test"}
