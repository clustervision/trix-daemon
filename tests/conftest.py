#!/usr/bin/env python3
# -*- coding: utf-8 -*-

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
A daemon built entirely in a temporary directory, with no /trinity tree needed.
"""

__author__      = "Sumit Sharma"
__copyright__   = "Copyright 2026, TrinityX [TRIX Daemon]"
__license__     = "GPL"
__version__     = "1.0"
__maintainer__  = "Sumit Sharma"
__email__       = "sumit.sharma@clustervision.com"
__status__      = "Production"

import os
import shutil
import sys

import pytest
from fastapi.testclient import TestClient

from trixd.app import create_app
from trixd.common import settings as configuration
from trixd.core import serving, tasks
from trixd.core.lifespan import start
from trixd.core.plugins.loader import MODULE_PREFIX
from trixd.core.plugins.registry import current as registry
from trixd.core.render import triggers
from trixd.core.render.engine import current as renders
from trixd.core.replication import applied, outbox
from trixd.core.replication import peering
from trixd.core.replication.sweep import current as sweep
from trixd.core.security import keys
from trixd.db import engine as database
from trixd.plugins.luna import hashes, persons
from trixd.plugins.luna.config import LUNA_INI_ENV
from trixd.plugins.osimage import jobs as osimage_jobs
from trixd.plugins.slurm import backend as slurm_backend

PLUGIN_SOURCE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                             "trixd", "plugins")


# What the installer writes into the shared vault file: 32 hexadecimal characters.
SHARED_SECRET: str = "004f2af45d3a4e161a7dd2d17fdae47f"


def build(tmp_path, algorithm: str = "HS256", monkeypatch=None):
    """
    Write a configuration and bring a daemon up against it.

    `monkeypatch` is how the Luna ini reaches the environment. Assigning it directly left
    the variable set for whatever ran next: the autouse fixture below clears it before each
    test, so the leak stayed inside the run, but a test asking what happens with no Luna
    configuration depended on nothing having built a rig first.
    """
    plugins = tmp_path / "plugins"
    if not plugins.exists():
        shutil.copytree(PLUGIN_SOURCE, plugins)
    trust = tmp_path / "trust.d"
    trust.mkdir(exist_ok=True)
    # Luna's own luna.ini, which the luna plugin reads for Luna's address and secret.
    luna_ini = tmp_path / "luna.ini"
    luna_ini.write_text(f"[API]\nENDPOINT = luna.test:7050\nPROTOCOL = https\n"
                        f"VERIFY_CERTIFICATE = no\nSECRET_KEY = {SHARED_SECRET}\n",
                        encoding="utf-8")
    if monkeypatch is not None:
        monkeypatch.setenv(LUNA_INI_ENV, str(luna_ini))
    else:
        os.environ[LUNA_INI_ENV] = str(luna_ini)

    ini = tmp_path / "trixd.ini"
    ini.write_text(
        "[LOGGER]\nLEVEL = warning\nLOGFILE =\n"
        "[API]\nBIND =\nINSECURE_BIND = 127.0.0.1:0\n"
        "USERNAME = tester\nPASSWORD = secret\nEXPIRY = 1h\n"
        f"[TOKENS]\nALGORITHM = {algorithm}\nSECRET_KEY = {SHARED_SECRET}\n"
        f'PRIVATE_KEY = {tmp_path / "trixd.ed25519"}\nKEY_ID = trixd-test\n'
        f"TRUST = {trust}\nISSUER = trixd\n"
        f'[DATABASE]\nURL = sqlite:///{tmp_path / "trixd.db"}\n'
        "[AUTH]\nCHAIN = local\nCACHE = 0s\n"
        f"[PLUGINS]\nDIRECTORY = {plugins}\nCUSTOM_DIRECTORY = {tmp_path / 'custom-plugins'}\n"
        "ENABLED = luna, directory, services\n",
        encoding="utf-8")

    config = configuration.set_current(configuration.load(str(ini)))
    if not config.tokens.shared and not os.path.isfile(config.tokens.private_key):
        keys.generate(config.tokens.private_key)

    application = create_app(with_lifespan=False)
    start(application)
    return application


@pytest.fixture(autouse=True)
def _own_luna_ini(monkeypatch):
    """
    Each test sees only the luna.ini it writes, and no test starts the hash timer
    unless it says so: both are put back afterwards.
    """
    monkeypatch.delenv(LUNA_INI_ENV, raising=False)
    monkeypatch.setattr(hashes, "INTERVAL", 0)
    yield


@pytest.fixture(autouse=True)
def _own_repos_dir(tmp_path, monkeypatch):
    """
    A finished build removes files from the repository directory: never the controller's own.
    """
    monkeypatch.setattr(osimage_jobs, "REPOS_DIR", str(tmp_path / "yum.repos.d"))


@pytest.fixture(autouse=True)
def _own_process_state():
    """
    The state that lives in the process rather than in a rig, put back afterwards.

    These are module-level singletons, so one test's leavings are in the next test's way:
    that is how a test passes alone and fails in a full run, and the other way round.
    Building a rig does not clear any of them, because none belongs to a database or a
    configuration file.

    Two of these earn their keep and the rest are insurance. The plugin registry is the one
    that actually bites: a test that loads a plugin of its own leaves it registered, so its
    hooks go on being dispatched into the next test's run - which shows up as a hook
    answering for a plugin that test never loaded. Taken out the way `unload` does, minus
    the route table, which is a fresh app per test anyway.

    The other is the outbox's in-flight set. A claim left behind makes the next test's
    sender skip that row and report nothing owed, with no error anywhere - and row ids
    restart at one in every fresh rig, so it is always row one that disappears. It cost the
    reviewer who found it three probes that stopped reproducing their own defects.

    The rest - the render engine, the applied record, the stall counts, the breaker, the
    sweep's last pass, the tokens peers issued, how many connections closed with nothing
    answered on them, what is held, refused and already said for a person reaching Luna,
    and when the slurm render began waiting on DNS and the names that resolved since - are
    cleared because they are process state that no rig owns, not because a test fails
    without them today.
    """
    standing = set(registry().plugins)
    yield
    for name in set(registry().plugins) - standing:
        tasks.unregister(name)
        triggers.forget(name)
        registry().plugins.pop(name, None)
    renders().forget_all()
    applied.forget_all()
    sweep().stubborn.clear()
    sweep().last = {}
    peering._tokens.clear()
    outbox._failures.clear()
    outbox._open.clear()
    outbox._sending.clear()
    serving._closed_unanswered = 0
    persons._held.clear()
    persons._refused.clear()
    persons._warned.clear()
    persons._said_no_delegate.clear()
    for loaded in (slurm_backend, sys.modules.get(f"{MODULE_PREFIX}slurm.backend")):
        if loaded is not None:  # the copy a rig loads is a module of its own
            loaded._deferred_since = 0.0
            loaded._resolved.clear()


@pytest.fixture()
def rig(tmp_path, monkeypatch):
    """
    A configured daemon: its own database, the shared secret, its own plugins.
    """
    return build(tmp_path, monkeypatch=monkeypatch)


@pytest.fixture()
def keypair_rig(tmp_path, monkeypatch):
    """
    The same daemon with the optional keypair algorithm selected instead.
    """
    return build(tmp_path, algorithm="EdDSA", monkeypatch=monkeypatch)


@pytest.fixture()
def interleave_once(monkeypatch):
    """
    Run another caller's whole change inside the first read of the next database session.

    A read, a change and a write across two sessions is lost at one seam, and a pair of
    threads has to be lucky to meet there; injected, the losing order is the only order the
    test can take. Returns the list the injection appends to, so a test can assert the other
    caller actually ran rather than measuring an interleaving that never happened.

    Behind every one of the first `times` reads, so a test can take the seam once or lose
    every round an amend is allowed.
    """
    def install(other, times: int = 1):
        """
        Arm it for the next session opened, and for its first `times` reads.
        """
        opened, fired = [], []
        real = database.session

        def session():
            """
            The next session, with its early reads carrying the other caller behind them.
            """
            handle = real()
            if opened:
                return handle
            opened.append(True)
            scalar = handle.scalar

            def read_then_interleave(*args, **kwargs):
                """
                Read, then let the other caller have the row, then answer with what we read.
                """
                row = scalar(*args, **kwargs)
                if len(fired) < times:
                    fired.append(True)
                    other()
                return row

            handle.scalar = read_then_interleave
            return handle

        monkeypatch.setattr(database, "session", session)
        return fired

    return install


@pytest.fixture()
def client(rig):
    """
    A client speaking to that daemon.
    """
    return TestClient(rig)


@pytest.fixture()
def token(client):
    """
    A token for the ini account, which is rootus.
    """
    answer = client.post("/api/v1/auth/token",
                         json={"username": "tester", "password": "secret"})
    assert answer.status_code == 201, answer.text
    return answer.json()["token"]


@pytest.fixture()
def headers(token):
    """
    Ready to pass to a request.
    """
    return {"x-access-tokens": token}
