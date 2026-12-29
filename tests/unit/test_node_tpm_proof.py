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
A node's sign-in: always a credential, and with cluster security on also what trixd decides
the node has to show, the TPM key Luna holds for it or else the measurement. Luna verifies
that, and trixd mints its own token on a proof found good and on nothing else. Luna is
stood in for at its HTTP answers.
"""

__author__      = "Antoine Schonewille"
__copyright__   = "Copyright 2026, TrinityX [TRIX Daemon]"
__license__     = "GPL"
__version__     = "1.0"
__maintainer__  = "Antoine Schonewille"
__email__       = "antoine.schonewille@clustervision.com"
__status__      = "Development"

import logging
from itertools import product

import pytest
import requests

from tests.conftest import SHARED_SECRET
from tests.unit.test_integrations import Answer
from trixd.api.v1 import auth as auth_routes
from trixd.common.constants import API_PREFIX
from trixd.core.security import audit, principals, tokens
from trixd.db import engine as database
from trixd.db import models
from trixd.plugins.luna import config as luna_config
from trixd.plugins.luna.client import LunaClient
from trixd.plugins.luna.config import LUNA_INI_ENV

ROUTE = f"{API_PREFIX}/auth/node"
LUNA = "https://luna.test:7050"
MEASUREMENT = "abc123"
KEY = "MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAE"
CREDENTIAL = {"username": "tester", "password": "secret"}
# What the hook sends first, and then with the challenge signed: the account rides along.
OFFER = {"tpm_sha256": MEASUREMENT, **CREDENTIAL, "tpm_pubkey": KEY}
PROOF = {**OFFER, "tpm_challenge": "the.challenge.signed", "tpm_signature": "c2lnbmVk"}
LUNAS_TOKEN = "lunas.own.token-never-to-leave-the-client"
REASON = ("Security is on and node001 has not proven its TPM key (other key); "
          "luna node change node001 --tpm_pubkey '' clears the stored key")


class Luna:
    """
    The session of the Luna client: Luna's node and cluster rows, and one answer on /tpm.
    """

    def __init__(self, tpm=None, security: bool = True, known: bool = True, **held) -> None:
        """
        What Luna holds for every node asked for, and what it answers a proof with.
        """
        self.tpm = tpm
        self.security = security
        self.known = known
        self.held = held
        self.proofs = []

    def request(self, method, url, **kwargs):
        """
        The node row and the cluster row, as Luna's config routes answer them.
        """
        if url == f"{LUNA}/config/cluster":
            return Answer(body={"config": {"cluster": {"security": self.security}}})
        assert url.startswith(f"{LUNA}/config/node/"), url
        if not self.known:
            return Answer(404)
        name = requests.utils.unquote(url.rsplit("/", 1)[1])
        return Answer(body={"config": {"node": {name: {"name": name, **self.held}}}})

    def post(self, url, **kwargs):
        """
        Luna's /tpm: the call is kept, and the answer is the one this Luna was given.
        """
        self.proofs.append((url, kwargs))
        answer = self.tpm(kwargs["json"]) if callable(self.tpm) else self.tpm
        if isinstance(answer, Exception):
            raise answer
        return answer


def _luna(monkeypatch, tpm=None, **luna) -> Luna:
    """
    The real Luna client as the node source, speaking to a Luna that answers from here.
    """
    client = LunaClient()
    client.session = Luna(tpm, **luna)
    monkeypatch.setattr(auth_routes.nodes, "current", lambda: client)
    return client.session


def _trail(outcome: str) -> list:
    """
    The detail of every node sign-in with that outcome in trixd's own audit trail.
    """
    return [row["detail"] for row in audit.read(principal="tester", outcome=outcome)
            if row["action"] == "auth.node"]


@pytest.fixture()
def logged(rig):
    """
    Every line the daemon logs, debug included.
    """
    lines = []
    handler = logging.Handler(logging.DEBUG)
    handler.emit = lambda record: lines.append(record.getMessage())
    logger = logging.getLogger("trixd")
    level = logger.level
    logger.setLevel(logging.DEBUG)
    logger.addHandler(handler)
    yield lines
    logger.removeHandler(handler)
    logger.setLevel(level)


def test_a_key_offered_is_answered_lunas_challenge(rig, client, monkeypatch):
    """
    A key held and offered without a signature: the node reads the challenge Luna made, in
    the shape and with the status it always read, and no token. Not without the credential:
    then no challenge is handed out and Luna is not asked for one.
    """
    luna = _luna(monkeypatch, Answer(body={"challenge": "the.challenge"}), tpm_pubkey=KEY)
    for account in ({}, {"username": "tester", "password": "wrong"}):
        answer = client.post(f"{ROUTE}/node001", json={"tpm_pubkey": KEY, **account})
        assert answer.status_code == 401 and "challenge" not in answer.text, answer.text
    assert luna.proofs == []
    answer = client.post(f"{ROUTE}/node001", json=OFFER)
    assert answer.status_code == 200, answer.text
    assert answer.json() == {"challenge": "the.challenge"}
    assert _trail("granted") == [], "a challenge is no token and no grant"
    assert [url for url, _ in luna.proofs] == [f"{LUNA}/tpm/node001"]


def test_a_proof_luna_finds_good_gets_a_token_of_trixd_and_never_lunas(rig, client, logged,
                                                                       monkeypatch):
    """
    Luna answers a proven key with a token of its own. The node gets trixd's token for that
    node; Luna's is in no answer, no log line and no audit row.
    """
    _luna(monkeypatch, Answer(body={"token": LUNAS_TOKEN}), tpm_pubkey=KEY)
    answer = client.post(f"{ROUTE}/node001", json=PROOF)
    assert answer.status_code == 201, answer.text
    assert set(answer.json()) == {"token"}
    claims = tokens.verify(answer.json()["token"])
    assert (claims.kind, claims.node) == ("node", "node001")
    assert _trail("granted") == ["on a credential and a proof of its TPM key"]
    assert LUNAS_TOKEN not in answer.text
    assert LUNAS_TOKEN not in "\n".join(logged)
    assert LUNAS_TOKEN not in str(audit.read())


@pytest.mark.parametrize("held, sent, shown", [
    ({"tpm_pubkey": KEY}, OFFER, {"tpm_pubkey": KEY}),
    ({"tpm_pubkey": KEY, "tpm_sha256": MEASUREMENT}, PROOF,
     {field: PROOF[field] for field in ("tpm_pubkey", "tpm_challenge", "tpm_signature")}),
    ({"tpm_pubkey": KEY}, {**PROOF, "tpm_signature": "", "tpm_challenge": ""},
     {"tpm_pubkey": KEY}),
    ({"tpm_pubkey": KEY}, {"tpm_sha256": MEASUREMENT, **CREDENTIAL}, {}),
    ({"tpm_sha256": MEASUREMENT}, PROOF, {"tpm_sha256": MEASUREMENT}),
    ({"tpm_sha256": MEASUREMENT}, {"tpm_sha256": "", **CREDENTIAL}, {}),
])
def test_luna_is_shown_what_the_node_has_to_show_and_never_an_account(rig, client,
                                                                      monkeypatch, held,
                                                                      sent, shown):
    """
    With a key held the key fields travel, otherwise the measurement; an empty field is
    left out, because Luna tells absent from empty. The username and the password never
    travel, and neither does a token of this daemon: with those Luna would admit an account.
    """
    luna = _luna(monkeypatch, Answer(401, {"message": "no"}), **held)
    assert client.post(f"{ROUTE}/node001", json=sent).status_code == 401
    (_, call), = luna.proofs
    assert call["json"] == shown
    assert not call.get("headers") and not call.get("auth"), "this daemon's own credential"


def test_luna_is_asked_as_luna_ini_says_and_within_the_time_every_call_gets(
        rig, client, tmp_path, monkeypatch):
    """
    The proof goes to Luna with the certificate checked where luna.ini asks for that, never
    through a proxy, and bound in time as every other call to Luna is.
    """
    checking = tmp_path / "checking.ini"
    checking.write_text("[API]\nENDPOINT = luna.test:7050\nPROTOCOL = https\n"
                        f"VERIFY_CERTIFICATE = yes\nSECRET_KEY = {SHARED_SECRET}\n",
                        encoding="utf-8")
    monkeypatch.setenv(LUNA_INI_ENV, str(checking))
    luna = _luna(monkeypatch, Answer(401, {"message": "no"}), tpm_pubkey=KEY)
    assert client.post(f"{ROUTE}/node001", json=PROOF).status_code == 401
    (_, call), = luna.proofs
    assert call.get("verify") not in (None, False)
    assert call["verify"] == luna_config.current().verify
    assert call.get("timeout") == luna_config.TIMEOUT
    assert call.get("proxies") == {"no_proxy": "luna.test"}


def test_a_matching_measurement_is_verified_with_luna(rig, client, monkeypatch):
    """
    No key held: the measurement is what the node shows, and Luna finding it good is a token.
    """
    _luna(monkeypatch, Answer(body={"token": LUNAS_TOKEN}), tpm_sha256=MEASUREMENT)
    answer = client.post(f"{ROUTE}/node001", json=OFFER)
    assert answer.status_code == 201, answer.text
    assert tokens.verify(answer.json()["token"]).node == "node001"
    assert _trail("granted") == ["on a credential and a matching measurement"]


@pytest.mark.parametrize("held, words", [
    ({"tpm_pubkey": KEY}, "node001 has not proven its TPM key"),
    ({"tpm_sha256": MEASUREMENT}, "the measurement does not match"),
])
@pytest.mark.parametrize("refusal, reason", [
    ({"message": REASON}, REASON),
    ({"message": {"message": "invalid TPM information"}}, "invalid TPM information"),
    ({"message": "Login Required"}, "Login Required"),
    ({"message": ["not", "words"]}, ""),
    ({}, ""),
    (None, ""),
])
def test_a_refusal_by_luna_is_refused_in_trixds_words(rig, client, monkeypatch, held, words,
                                                      refusal, reason):
    """
    Luna refuses: the node reads what trixd always answered and nothing of Luna's reason,
    which is in trixd's own trail for whoever has to fix the node. Luna is asked once.
    """
    luna = _luna(monkeypatch, Answer(401, refusal), **held)
    answer = client.post(f"{ROUTE}/node001", json=PROOF)
    assert answer.status_code == 401, answer.text
    assert answer.json()["message"] == words
    assert "token" not in answer.text and "luna node change" not in answer.text
    assert _trail("refused") == [f"{words}: {reason!r}"]
    assert _trail("granted") == []
    assert len(luna.proofs) == 1, "a refusal is Luna's answer, not a reason to ask again"


@pytest.mark.parametrize("tpm", [
    requests.ConnectionError("refused"),
    requests.Timeout("slow"),
    Answer(500, {"message": "broken"}),
    Answer(500, {"token": LUNAS_TOKEN}),
    Answer(400, {"message": "data is not valid json"}),
    Answer(404),
    Answer(201, {"token": LUNAS_TOKEN}),
    Answer(200, text="<html>not JSON</html>"),
    Answer(200),
    Answer(200, {}),
    Answer(200, ["token"]),
    Answer(200, {"token": 1}),
    Answer(200, {"token": ""}),
    Answer(200, {"token": None}),
    Answer(200, {"token": {"token": LUNAS_TOKEN}}),
    Answer(200, {"challenge": 1}),
    Answer(200, {"challenge": ""}),
    Answer(200, {"message": "fine"}),
    Answer(200, {"token": LUNAS_TOKEN, "challenge": "the.challenge"}),
    Answer(200, {"token": LUNAS_TOKEN, "message": "but"}),
])
@pytest.mark.parametrize("held", [{"tpm_pubkey": KEY}, {"tpm_sha256": MEASUREMENT}])
def test_no_readable_answer_from_luna_is_no_token(rig, client, monkeypatch, tpm, held):
    """
    Luna away, failing, or answering anything that is not plainly a challenge, a token or
    a refusal: the node is told Luna is unavailable, as on every other route, and gets
    neither a token nor a challenge.
    """
    _luna(monkeypatch, tpm, **held)
    answer = client.post(f"{ROUTE}/node001", json=PROOF)
    assert answer.status_code == 503, answer.text
    assert set(answer.json()) == {"message"} and "Luna" in answer.json()["message"]
    assert LUNAS_TOKEN not in answer.text
    assert _trail("granted") == []


def test_a_challenge_where_the_measurement_decides_is_no_answer_for_the_node(rig, client,
                                                                            monkeypatch):
    """
    Only a proof found good is a token: a challenge nobody asked for is a refusal.
    """
    _luna(monkeypatch, Answer(body={"challenge": "the.challenge"}), tpm_sha256=MEASUREMENT)
    answer = client.post(f"{ROUTE}/node001", json=OFFER)
    assert answer.status_code == 401, answer.text
    assert "challenge" not in answer.text and _trail("granted") == []


def test_a_node_luna_does_not_know_is_refused_before_anything_is_verified(rig, client,
                                                                          monkeypatch):
    """
    The name goes into Luna's address, so it has to be a node Luna knows first.
    """
    luna = _luna(monkeypatch, Answer(body={"token": LUNAS_TOKEN}), known=False)
    answer = client.post(f"{ROUTE}/node001", json=PROOF)
    assert answer.status_code == 401, answer.text
    assert answer.json()["message"] == "node001 is not a node Luna knows"
    assert luna.proofs == []


def test_the_node_name_is_quoted_into_lunas_address(rig, client, monkeypatch):
    """
    A name with characters an address gives a meaning to reaches Luna as one path segment.
    """
    luna = _luna(monkeypatch, Answer(401, {"message": "no"}), tpm_pubkey=KEY)
    assert client.post(f"{ROUTE}/node%3F1%23x%20y", json=PROOF).status_code == 401
    assert [url for url, _ in luna.proofs] == [f"{LUNA}/tpm/node%3F1%23x%20y"]


def test_with_neither_a_key_nor_a_measurement_held_the_node_is_refused(rig, client,
                                                                      monkeypatch):
    """
    Security on and Luna holds nothing for the node: nothing it sends gets it a token, the
    refusal names both and is in the trail under the account, and Luna is not asked, so no
    key is ever registered on an account through this daemon.
    """
    luna = _luna(monkeypatch, Answer(body={"token": LUNAS_TOKEN}), tpm_pubkey=None,
                 tpm_sha256=None)
    for body in (CREDENTIAL, OFFER, PROOF, {"tpm_sha256": "", **CREDENTIAL}):
        answer = client.post(f"{ROUTE}/node001", json=body)
        assert answer.status_code == 401, (body, answer.text)
        assert answer.json()["message"] == "node001 has no TPM key or measurement recorded"
    assert _trail("refused") == ["node001 has no TPM key or measurement recorded"] * 4
    assert luna.proofs == []


def test_a_long_reason_with_line_breaks_is_one_short_line_in_log_and_trail(rig, client,
                                                                          logged,
                                                                          monkeypatch):
    """
    Luna's reason comes from outside: it starts no line of its own in the log and fills
    neither the log nor the trail.
    """
    reason = "no proof\nERROR something else happened " + "x" * 100000
    _luna(monkeypatch, Answer(401, {"message": reason}), tpm_pubkey=KEY)
    assert client.post(f"{ROUTE}/node001", json=PROOF).status_code == 401
    (line,) = [line for line in logged if "node token for node001 refused" in line]
    (detail,) = _trail("refused")
    for kept in (line, detail):
        assert "no proof" in kept
        assert "\n" not in kept and len(kept) < 500


@pytest.mark.parametrize("held", [{"tpm_pubkey": KEY}, {"tpm_sha256": MEASUREMENT}])
def test_security_switched_off_between_the_question_and_the_proof_is_no_token(
        rig, client, monkeypatch, held):
    """
    trixd read security on, and Luna has it off by the time it verifies. Luna then admits
    an account and issues its token whatever the proof is worth - but it is shown no
    account, so it refuses, and so does trixd.
    """
    def security_off(shown):
        """
        Luna's /tpm with security off: the account decides, and the proof refuses nobody.
        """
        if shown.get("username") and shown.get("password"):
            return Answer(body={"token": LUNAS_TOKEN})
        return Answer(401, {"message": "Login Required"})

    _luna(monkeypatch, security_off, **held)
    for body in (PROOF, OFFER, CREDENTIAL):
        answer = client.post(f"{ROUTE}/node001", json=body)
        assert answer.status_code == 401, (body, answer.text)
    assert _trail("granted") == []


@pytest.mark.parametrize("held", [{}, {"tpm_pubkey": KEY}, {"tpm_sha256": MEASUREMENT}])
def test_with_security_off_the_credential_decides_and_luna_verifies_nothing(rig, client,
                                                                           monkeypatch, held):
    """
    Security off: the credential decides, whatever Luna holds. A key offered, missing or
    half-proven costs no token, is answered no challenge, stands in for nothing, and
    Luna's /tpm is never called.
    """
    luna = _luna(monkeypatch, Answer(body={"token": LUNAS_TOKEN}), security=False, **held)
    for extra in ({}, {"tpm_pubkey": KEY}, {"tpm_sha256": MEASUREMENT},
                  {field: PROOF[field] for field in PROOF if field not in CREDENTIAL}):
        answer = client.post(f"{ROUTE}/node001", json={**CREDENTIAL, **extra})
        assert answer.status_code == 201 and set(answer.json()) == {"token"}, answer.text
        assert tokens.verify(answer.json()["token"]).node == "node001"
        answer = client.post(f"{ROUTE}/node001", json=extra)
        assert answer.status_code == 401, (extra, answer.text)
        assert answer.json()["message"] == "a valid credential is required"
    assert luna.proofs == []


ACCOUNTS: dict = {"right": CREDENTIAL, "wrong": {"username": "tester", "password": "wrong"},
                  "none": {},
                  "a reader": {"username": "looker", "password": "a long passphrase"},
                  "the node role from a directory": {"username": "trixd-node",
                                                     "password": "a long passphrase"}}
STORED: dict = {"key": {"tpm_pubkey": KEY}, "measurement": {"tpm_sha256": MEASUREMENT},
                "nothing": {}}
SHOWN: dict = {"right": {field: PROOF[field] for field in PROOF if field not in CREDENTIAL},
               "wrong": {"tpm_sha256": "other", "tpm_pubkey": KEY,
                         "tpm_challenge": PROOF["tpm_challenge"], "tpm_signature": "b3RoZXI="},
               "none": {}}


def _principal(name: str, role: str) -> None:
    """
    A local user holding that role, with the password the table signs in with.
    """
    handle = database.session()
    try:
        handle.add(models.Principal(name=name, role=role, password_digest=(
            principals.hash_password("a long passphrase"))))
        handle.commit()
    finally:
        handle.close()
    principals.CACHE.clear()


def _verifying(shown: dict) -> Answer:
    """
    Luna's /tpm with security on: its token for the proven key or the matching measurement.
    """
    if shown in ({"tpm_sha256": MEASUREMENT},
                 {field: PROOF[field] for field in auth_routes.KEY_PROOF}):
        return Answer(body={"token": LUNAS_TOKEN})
    return Answer(401, {"message": "invalid TPM information"})


@pytest.mark.parametrize("security, account, stored, shown",
                         product((True, False), ACCOUNTS, STORED, SHOWN))
def test_the_whole_table_of_a_node_sign_in(rig, client, monkeypatch, security, account,
                                           stored, shown):
    """
    A token takes the right credential always, and with security on also the right proof
    of what Luna holds for the node; a node Luna holds nothing for then gets none. Luna
    verifies only for a caller whose credential held, and only with security on: not for
    a role that may not act for a node, nor for the node role checked by a directory.
    """
    _principal("looker", "reader")
    _principal("trixd-node", "node")
    if account == "the node role from a directory":
        monkeypatch.setattr(principals.chain, "authenticate",
                            lambda handle, name, password: ({"name": name}, "pam"))
    luna = _luna(monkeypatch, _verifying, security=security, **STORED[stored])
    answer = client.post(f"{ROUTE}/node001", json={**ACCOUNTS[account], **SHOWN[shown]})
    admitted = account == "right"
    proven = stored != "nothing" and shown == "right"
    if admitted and (proven or not security):
        assert answer.status_code == 201, answer.text
        assert tokens.verify(answer.json()["token"]).node == "node001"
    else:
        assert answer.status_code == 401, answer.text
        assert set(answer.json()) == {"message"}
    assert LUNAS_TOKEN not in answer.text
    assert len(luna.proofs) == (1 if security and admitted and stored != "nothing" else 0)
