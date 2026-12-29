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
A node's sign-in when Luna holds a TPM key for it: with cluster security on, only a signature
by that key over a challenge this daemon issued gets the node its token. Luna is stood in for.
"""

__author__      = "Antoine Schonewille"
__copyright__   = "Copyright 2026, TrinityX [TRIX Daemon]"
__license__     = "GPL"
__version__     = "1.0"
__maintainer__  = "Antoine Schonewille"
__email__       = "antoine.schonewille@clustervision.com"
__status__      = "Development"

from base64 import b64encode
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import jwt
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from fastapi.testclient import TestClient

from tests.conftest import SHARED_SECRET
from trixd.api.v1 import auth as auth_routes
from trixd.common.constants import API_PREFIX
from trixd.core.security import audit, tokens
from trixd.db import engine as database
from trixd.db import models

ROUTE = f"{API_PREFIX}/auth/node"
MEASUREMENT = "abc123"
CREDENTIAL = {"username": "tester", "password": "secret"}


def _public(key) -> str:
    """
    A public key as the node sends it and Luna stores it: DER, one base64 line.
    """
    return b64encode(key.public_key().public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo)).decode()


def _signed(key, text: str) -> str:
    """
    The signature a TPM gives over the challenge: DER ECDSA with SHA-256, base64.
    """
    return b64encode(key.sign(text.encode(), ec.ECDSA(hashes.SHA256()))).decode()


def _luna(monkeypatch, security: bool = True, **held) -> None:
    """
    A Luna that knows any node asked for and holds for each what the test names.
    """
    luna = SimpleNamespace(node=lambda name: {"name": name, **held},
                           enforcing_security=lambda: security)
    monkeypatch.setattr(auth_routes.nodes, "current", lambda: luna)


def _challenge(client, key, node: str = "node001") -> str:
    """
    The challenge the daemon answers to a key offered without a signature.
    """
    answer = client.post(f"{ROUTE}/{node}", json={"tpm_pubkey": _public(key)})
    assert answer.status_code == 200, answer.text
    assert set(answer.json()) == {"challenge"}, answer.text
    return answer.json()["challenge"]


def _proof(key, challenge: str, signer=None) -> dict:
    """
    The second request of a sign-in: the key, the challenge and the signature over it.
    """
    return {"tpm_pubkey": _public(key), "tpm_challenge": challenge,
            "tpm_signature": _signed(signer or key, challenge)}


def _refusals() -> list:
    """
    The detail of every refused node sign-in in the audit trail.
    """
    audit.flush()
    handle = database.session()
    try:
        return [row.detail for row in handle.query(models.Audit).filter(
            models.Audit.action == "auth.node", models.Audit.outcome == "refused").all()]
    finally:
        handle.close()


@pytest.fixture()
def key():
    """
    The node's own key, as its TPM would hold it.
    """
    return ec.generate_private_key(ec.SECP256R1())


def test_a_proven_key_gets_the_node_its_token(rig, client, key, monkeypatch):
    """
    Security on and a key held: the challenge signed by that key is what opens the door.
    """
    _luna(monkeypatch, tpm_pubkey=_public(key))
    answer = client.post(f"{ROUTE}/node001", json=_proof(key, _challenge(client, key)))
    assert answer.status_code == 201, answer.text
    claims = tokens.verify(answer.json()["token"])
    assert (claims.kind, claims.node) == ("node", "node001")


def test_the_same_proof_holds_under_the_keypair_algorithm(keypair_rig, key, monkeypatch):
    """
    The challenge is signed with whatever this daemon signs with, not the shared secret alone.
    """
    client = TestClient(keypair_rig)
    _luna(monkeypatch, tpm_pubkey=_public(key))
    answer = client.post(f"{ROUTE}/node001", json=_proof(key, _challenge(client, key)))
    assert answer.status_code == 201, answer.text


def test_the_measurement_no_longer_counts_once_a_key_is_held(rig, client, key, monkeypatch):
    """
    The measurement is a string anyone who saw it can repeat: with a key held it opens
    nothing, alone or beside a credential, and the refusal is in the trail.
    """
    _luna(monkeypatch, tpm_pubkey=_public(key), tpm_sha256=MEASUREMENT)
    answer = client.post(f"{ROUTE}/node001", json={"tpm_sha256": MEASUREMENT, **CREDENTIAL})
    assert answer.status_code == 401, answer.text
    assert "must prove it" in answer.json()["message"], answer.text
    assert any("must prove it" in detail for detail in _refusals())


@pytest.mark.parametrize("case, says", [
    ("another key", "not the one recorded"),
    ("signed by another key", "does not prove"),
    ("challenge for another node", "for another node"),
    ("expired challenge", "expired"),
    ("challenge of Luna's audience", "not one this daemon issued"),
    ("a token as the challenge", "not one this daemon issued"),
    ("signature is not base64", "cannot be read"),
])
def test_what_is_not_a_proof_is_refused(rig, client, key, monkeypatch, case, says):
    """
    Each way a second request can fall short of a proof is refused, saying which, and
    audited; the valid proof passes in the same daemon, so the refusal is not the rig's.
    """
    _luna(monkeypatch, tpm_pubkey=_public(key))
    challenge = _challenge(client, key)
    valid = client.post(f"{ROUTE}/node001", json=_proof(key, challenge))
    assert valid.status_code == 201, valid.text

    other = ec.generate_private_key(ec.SECP256R1())
    claims = jwt.decode(challenge, options={"verify_signature": False})
    if case == "another key":
        body = _proof(other, challenge)
    elif case == "signed by another key":
        body = _proof(key, challenge, signer=other)
    elif case == "challenge for another node":
        body = _proof(key, _challenge(client, key, node="node002"))
    elif case == "expired challenge":
        past = datetime.now(timezone.utc) - timedelta(seconds=1)
        body = _proof(key, jwt.encode({**claims, "exp": past}, SHARED_SECRET, "HS256"))
    elif case == "challenge of Luna's audience":
        body = _proof(key, jwt.encode({**claims, "aud": "tpm-challenge"}, SHARED_SECRET,
                                      "HS256"))
    elif case == "a token as the challenge":
        body = _proof(key, valid.json()["token"])
    else:
        body = {**_proof(key, challenge), "tpm_signature": "not base64!"}

    answer = client.post(f"{ROUTE}/node001", json=body)
    assert answer.status_code == 401, answer.text
    assert says in answer.json()["message"], answer.text
    assert any(says in detail for detail in _refusals()), _refusals()


def test_a_challenge_is_not_a_token(rig, client, key, monkeypatch):
    """
    A challenge is signed with the key that signs tokens, so it must open no route.
    """
    _luna(monkeypatch, tpm_pubkey=_public(key))
    challenge = _challenge(client, key)
    for header in ({"x-access-tokens": challenge}, {"Authorization": f"Bearer {challenge}"}):
        answer = client.get(f"{API_PREFIX}/auth/whoami", headers=header)
        assert answer.status_code == 401, answer.text


def test_a_held_key_of_another_curve_proves_nothing(rig, client, monkeypatch):
    """
    Only a P-256 key is a key the node's TPM made: a valid signature by a held key of
    another curve is refused.
    """
    other_curve = ec.generate_private_key(ec.SECP384R1())
    _luna(monkeypatch, tpm_pubkey=_public(other_curve))
    answer = client.post(f"{ROUTE}/node001",
                         json=_proof(other_curve, _challenge(client, other_curve)))
    assert answer.status_code == 401, answer.text
    assert "not a P-256 key" in answer.json()["message"], answer.text


def test_a_check_that_breaks_refuses(rig, client, key, monkeypatch):
    """
    With security on the proof is the node's only authenticator, so a fault in checking it
    is a refusal in the trail, never a token and never a 500.
    """
    _luna(monkeypatch, tpm_pubkey=_public(key))
    body = _proof(key, _challenge(client, key))

    def broken(*args, **kwargs):
        """
        A fault nobody planned for.
        """
        raise RuntimeError("broken")

    monkeypatch.setattr(auth_routes, "load_der_public_key", broken, raising=False)
    answer = client.post(f"{ROUTE}/node001", json=body)
    assert answer.status_code == 401, answer.text
    assert "could not be checked" in answer.json()["message"], answer.text
    assert any("could not be checked" in detail for detail in _refusals())


def test_without_a_held_key_the_measurement_decides_as_before(rig, client, key, monkeypatch):
    """
    Security on and no key held: no challenge is answered, the measurement is compared, and
    an offered key changes neither a match nor a mismatch.
    """
    _luna(monkeypatch, tpm_pubkey=None, tpm_sha256=MEASUREMENT)
    offered = {"tpm_pubkey": _public(key)}
    answer = client.post(f"{ROUTE}/node001", json={"tpm_sha256": MEASUREMENT, **offered})
    assert answer.status_code == 201 and "token" in answer.json(), answer.text
    assert client.post(f"{ROUTE}/node001",
                       json={"tpm_sha256": MEASUREMENT}).status_code == 201
    assert client.post(f"{ROUTE}/node001",
                       json={"tpm_sha256": "wrong", **offered}).status_code == 401
    assert client.post(f"{ROUTE}/node001", json=offered).status_code == 401


def test_with_neither_a_key_nor_a_measurement_held_the_node_is_refused(rig, client, key,
                                                                      monkeypatch):
    """
    Security on and Luna holds nothing for the node: nothing it sends gets it a token.
    """
    _luna(monkeypatch, tpm_pubkey=None, tpm_sha256=None)
    for body in ({}, CREDENTIAL, {"tpm_pubkey": _public(key)}, {"tpm_sha256": ""},
                 {**_proof(key, "x"), **CREDENTIAL}):
        answer = client.post(f"{ROUTE}/node001", json=body)
        assert answer.status_code == 401, (body, answer.text)


@pytest.mark.parametrize("held", [{}, {"tpm_pubkey": "held"}, {"tpm_sha256": MEASUREMENT}])
def test_with_security_off_a_key_never_refuses_and_never_admits(rig, client, key,
                                                                monkeypatch, held):
    """
    Security off: the credential decides, whatever Luna holds. A key offered, missing,
    wrong or half-proven costs no token, is answered no challenge, and stands in for nothing.
    """
    _luna(monkeypatch, security=False, **held)
    for extra in ({}, {"tpm_pubkey": _public(key)}, _proof(key, "not a challenge"),
                  {"tpm_signature": "x"}):
        answer = client.post(f"{ROUTE}/node001", json={**CREDENTIAL, **extra})
        assert answer.status_code == 201 and "token" in answer.json(), (extra, answer.text)
        answer = client.post(f"{ROUTE}/node001", json=extra)
        assert answer.status_code == 401, (extra, answer.text)
