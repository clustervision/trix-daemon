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
Where a caller logs in, and where a node gets its token: on a credential, and on its TPM
key or measurement where the cluster enforces security.
"""

__author__      = "Sumit Sharma"
__copyright__   = "Copyright 2026, TrinityX [TRIX Daemon]"
__license__     = "GPL"
__version__     = "1.0"
__maintainer__  = "Sumit Sharma"
__email__       = "sumit.sharma@clustervision.com"
__status__      = "Production"

from fastapi import APIRouter, Body, Depends, Path
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from sqlalchemy.orm import Session

from trixd.api.v1 import docs
from trixd.common import logging as trixlog
from trixd.common.constants import (API_PREFIX, ROLE_NODE, ROLE_NONE, ROLE_OPERATOR,
                                    SOURCE_LOCAL, TOKEN_KIND_NODE)
from trixd.common.errors import Unauthenticated
from trixd.common.settings import current as settings
from trixd.core.security import access, audit, nodes, principals, tokens
from trixd.core.security.gate import Caller, guard
from trixd.db import engine as database
from trixd.db.engine import scoped

LOGGER = trixlog.get("auth")

router = APIRouter(prefix=f"{API_PREFIX}/auth", tags=["auth"])
# What the document shows: a token's shape, and a measurement as Luna stores one.
TOKEN_EXAMPLE: dict = {"token": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
                                "eyJzdWIiOiJhbGljZSIsImtpbmQiOiJ1c2VyIn0.c2lnbmF0dXJl"}
MEASUREMENT: str = "9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08"
CHALLENGE_EXAMPLE: dict = {"challenge": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9."
                                        "eyJub2RlIjoibm9kZTAwMSJ9.c2lnbmF0dXJl"}
# What a node has to show with security on: its TPM key where one is held for it, the
# measurement otherwise. The username and the password are never part of it.
KEY_PROOF: tuple = ("tpm_pubkey", "tpm_challenge", "tpm_signature")
MEASUREMENT_PROOF: tuple = ("tpm_sha256",)
# How much of the reason a refused proof came back with is logged and kept in the trail.
REASON_SHOWN: int = 300


class Credentials(BaseModel):
    """
    What a person or a service presents to log in.
    """

    username: str
    password: str


class NodeProof(BaseModel):
    """
    What a node presents after boot: a credential, and a proof of its TPM key or a measurement.
    """

    tpm_sha256: str = ""
    tpm_pubkey: str = ""
    tpm_challenge: str = ""
    tpm_signature: str = ""
    username: str = ""
    password: str = ""


class Token(BaseModel):
    """
    A minted token.
    """

    token: str


@router.post("/token", response_model=Token, status_code=201,
             summary="Sign in: exchange a username and password for a token",
             description=(
                 "The ini account is checked against `trixd.ini`; anyone else against the "
                 "sources in `[AUTH] CHAIN` in order, local, pam and ldap, and the first that "
                 "knows the name decides.\n\n"
                 "The token is valid for `[API] EXPIRY`, an hour by default. Send it on every "
                 "call as `x-access-tokens: <token>` or `Authorization: Bearer <token>`, or "
                 "paste it into **Authorize** on this page. Luna accepts it too, as its "
                 "administrator for the ini account only."),
             responses=docs.answers(TOKEN_EXAMPLE, "The token", status=201,
                                    errors={401: "The username or password is incorrect"}))
def issue(body: Credentials = Body(openapi_examples=docs.example(
              {"username": "alice", "password": "a long passphrase"})),
          handle: Session = Depends(scoped)) -> Token:
    """
    Resolve the caller through the chain, then sign a token naming them.
    """
    who = principals.authenticate(handle, body.username, body.password)
    if who is None:
        LOGGER.warning("failed login for %s", body.username)
        audit.refused(body.username, "auth.token", detail="username or password")
        raise Unauthenticated("username or password is incorrect")
    allowed, held = access.permits(who, ROLE_NONE)
    if not allowed:
        LOGGER.warning("login for %s refused: it holds %s", who.name, held)
        audit.refused(who.name, "auth.token", detail=f"holds {held}")
        # The same answer as a wrong password: the trail says which, the reply does not.
        raise Unauthenticated("username or password is incorrect")
    audit.granted(who.name, "auth.token", detail=f"through {who.source}",
                  handle=handle)
    return Token(token=tokens.mint(who.name, expiry=settings().api.expiry, source=who.source))


@router.post("/node/{node}", response_model=Token, status_code=201,
             summary="A node gets a token for itself",
             description=(
                 "How a node signs in after boot. Always with a credential: the daemon's own "
                 "account, or one holding a role that may act for a node. When the cluster "
                 "enforces security the node shows more beside it, in every request, and "
                 "Luna verifies it. Where Luna holds a TPM key for the node, the node proves "
                 "that key: it sends it as `tpm_pubkey`, is answered a challenge, signs it "
                 "in its TPM and sends `tpm_pubkey`, `tpm_challenge` and `tpm_signature`. "
                 "With no key held, the node presents its TPM measurement, `tpm_sha256`, "
                 "which must match what Luna holds for it; a node Luna holds neither for "
                 "gets no token. Never on the node name alone, and never on being merely a "
                 "known user: this token is the node's identity, and Luna honours it as "
                 "such.\n\n"
                 "The token is confined to that node: it is accepted only on node routes for "
                 "the node it names, such as `PATCH /api/v1/prometheus/hw-rules/{node}`."),
             responses={
                 **docs.answers(CHALLENGE_EXAMPLE, "A challenge for the node to sign; no "
                                "token yet"),
                 **docs.answers(TOKEN_EXAMPLE, "A token for this node alone",
                                status=201, errors={
                                    401: ("Luna does not know the node, no valid credential "
                                          "was given, or the cluster enforces security and "
                                          "the TPM key is not proven or the measurement "
                                          "does not match"),
                                    503: ("Luna is not answering, so the node cannot be "
                                          "verified")})})
def issue_node(node: str = Path(description="The node, as Luna names it",
                                openapi_examples=docs.example("node001")),
               body: NodeProof = Body(openapi_examples=docs.example({"tpm_sha256": MEASUREMENT}))
               ) -> Token | JSONResponse:
    """
    A node token: on a credential, and when the cluster enforces security also on the
    proof of the node's TPM key or its measurement, verified with Luna. Never on the node
    name alone.
    """
    record = nodes.current().node(node)
    if not record:
        raise Unauthenticated(f"{node} is not a node Luna knows")

    # A credential first, whether the cluster enforces security or not: what a node proves
    # below comes beside it, never in its place. The token minted here is one Luna accepts
    # too, so the node name alone can never be enough.
    handle = database.session()
    try:
        who = principals.authenticate(handle, body.username, body.password)
    finally:
        handle.close()
    if who is None:
        LOGGER.warning("node token for %s refused: no valid credential", node)
        audit.refused(body.username, "auth.node", node, "no valid credential")
        raise Unauthenticated("a valid credential is required")
    # Being known is not enough. This mints a node's identity, and Luna honours it as that
    # node's own, so any account the chain resolves - a person with a shell on the
    # controller - could become any node on both daemons. The daemon's own account passes
    # as rootus; anyone else needs a role that says they may act for a node.
    allowed, held = access.permits(who, ROLE_OPERATOR)
    needs = ROLE_OPERATOR
    if held == ROLE_NODE:
        # The node account is a user of trixd's own: a directory's password never stands in.
        allowed, needs = who.source == SOURCE_LOCAL, f"{SOURCE_LOCAL}, not {who.source}"
    if not allowed:
        LOGGER.warning("node token for %s refused: %s holds %s", node, who.name, held)
        audit.refused(who.name, "auth.node", node, f"holds {held}, needs {needs}")
        # The same answer as no credential at all: which of the two it was belongs in the
        # trail, not in a reply that would say whether the password was right.
        raise Unauthenticated("a valid credential is required")

    how = "on a credential"
    if nodes.current().enforcing_security():
        if record.get("tpm_pubkey"):
            shows, unproven = KEY_PROOF, f"{node} has not proven its TPM key"
        elif record.get("tpm_sha256"):
            shows, unproven = MEASUREMENT_PROOF, "the measurement does not match"
        else:
            unproven = f"{node} has no TPM key or measurement recorded"
            LOGGER.warning("node token for %s refused: %s", node, unproven)
            audit.refused(who.name, "auth.node", node, unproven)
            raise Unauthenticated(unproven)
        presented = {field: getattr(body, field) for field in shows if getattr(body, field)}
        outcome, said = nodes.current().verify_proof(node, presented)
        if outcome == nodes.CHALLENGE and shows is KEY_PROOF:
            return JSONResponse({"challenge": said})
        if outcome != nodes.PROVEN:
            # Only a proof found good opens the door; why it was not is for the trail,
            # escaped and cut, because it came from outside.
            why = f"{unproven}: {said[:REASON_SHOWN]!r}"
            LOGGER.warning("node token for %s refused: %s", node, why)
            audit.refused(who.name, "auth.node", node, why)
            raise Unauthenticated(unproven)
        how += (" and a proof of its TPM key" if shows is KEY_PROOF
                else " and a matching measurement")

    audit.granted(who.name, "auth.node", node, how)
    return _node_token(node)


def _node_token(node: str) -> Token:
    """
    A token scoped to one node, which Luna confines to that node's own endpoints.
    """
    return Token(token=tokens.mint(node, kind=TOKEN_KIND_NODE,
                                   expiry=settings().api.expiry, node=node))


@router.get("/whoami", summary="Who this token names, and what they hold here",
            description=(
                "Who the token names and how trixd sees them: `kind` is `user`, `node` or "
                "`service`; `source` is where the name was checked, `ini`, `local`, `pam`, "
                "`ldap`, `peercred`, or `luna` for a token Luna issued; `role` is the role "
                "held here; `rootus` is true for the ini account, which passes every check "
                "whatever its role. Any signed-in user may ask, role `none` included."),
            responses=docs.answers({"principal": "alice", "kind": "user", "source": "local",
                                    "role": "reader", "rootus": False, "issuer": "trixd"},
                                   "Who the token names"))
def whoami(caller: Caller = Depends(guard())) -> dict:
    """
    Who the token names and where they sit on the ladder.
    """
    return {
        "principal": caller.name,
        "kind": caller.kind,
        "source": caller.claims.source,
        "role": caller.role,
        "rootus": caller.rootus,
        "issuer": caller.claims.issuer,
    }
