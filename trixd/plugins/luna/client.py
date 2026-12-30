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
Reading Luna objects by name over Luna's own API.
"""

__author__      = "Sumit Sharma"
__copyright__   = "Copyright 2026, TrinityX [TRIX Daemon]"
__license__     = "GPL"
__version__     = "1.0"
__maintainer__  = "Sumit Sharma"
__email__       = "sumit.sharma@clustervision.com"
__status__      = "Production"

from urllib.parse import quote

import requests
import urllib3

from trixd.common import logging as trixlog
from trixd.common.constants import TOKEN_HEADER
from trixd.common.errors import ServiceUnavailable, Unauthenticated
from trixd.core.security import nodes
from trixd.plugins.luna import config as luna_config
from trixd.plugins.luna import credentials

LOGGER = trixlog.get("luna")

urllib3.disable_warnings()


class LunaClient:
    """
    A thin client. It never models a Luna object, it only carries one.
    """

    def __init__(self) -> None:
        """
        No connection yet: the token is fetched on first use.
        """
        self.session = requests.Session()

    @property
    def base(self) -> str:
        """
        The address Luna answers on, with its protocol, as Luna's own luna.ini says.
        """
        return luna_config.current().base

    def _headers(self, renew: bool = False) -> dict:
        """
        The token header Luna expects. The one cache lives in credentials, so this asks
        for a token rather than keeping a second one of its own.
        """
        try:
            return {TOKEN_HEADER: credentials.get_token(renew=renew)}
        except Unauthenticated as error:
            raise ServiceUnavailable(f"no token for Luna: {error.message}") from None

    def request(self, method: str, uri: str, payload=None, params: dict = None):
        """
        One call to Luna, refreshing the token once if it has expired.
        """
        config = luna_config.current()
        url = f'{config.base}/{uri.lstrip("/")}'
        for attempt in (1, 2):
            try:
                answer = self.session.request(
                    method, url, headers=self._headers(renew=attempt == 2), json=payload,
                    params=params, timeout=luna_config.TIMEOUT, verify=config.verify,
                    proxies={"no_proxy": config.host})
            except requests.RequestException as error:
                raise ServiceUnavailable(f"Luna is not answering: {error}") from None
            if answer.status_code in (401, 403) and attempt == 1:
                # The token was refused: ask for a new one rather than the held one.
                continue
            if answer.status_code == 404:
                return None
            if answer.status_code >= 400:
                raise ServiceUnavailable(
                    f"Luna answered {answer.status_code} for {uri}")
            if not answer.content:
                return None
            try:
                return answer.json()
            except ValueError:
                return answer.text
        return None

    def get(self, uri: str, params: dict = None):
        """
        A GET against Luna, decoded.
        """
        return self.request("GET", uri, params=params)

    def post(self, uri: str, payload=None):
        """
        A POST against Luna, decoded.
        """
        return self.request("POST", uri, payload=payload)

    def nodes(self) -> dict:
        """
        Every node, keyed by name.

        Nothing to read is a cluster with no nodes: Luna answers config/node 404 when it
        holds none, so that is the only empty it has. An answer that is there but is not
        this envelope is a failure instead, as it is for the cluster flag below: read as
        "no nodes" it empties every file rendered from this list - the genders file and
        the slurm blocks - while the render records a healthy pass over nothing.
        """
        answer = self.get("config/node")
        if answer is None:
            return {}
        held = answer.get("config") if isinstance(answer, dict) else None
        found = held.get("node") if isinstance(held, dict) else None
        if not isinstance(found, dict):
            raise ServiceUnavailable(
                "Luna answered config/node in a shape this daemon cannot read, so the "
                "nodes already configured are kept")
        return found

    def node(self, name: str) -> dict:
        """
        One node by name, or None.
        """
        # Quoted, because the name comes off an unauthenticated route and is interpolated
        # into a path: requests passes ?, # and / through, and Starlette has already turned
        # %2f back into / by the time the route is matched.
        answer = self.get(f"config/node/{quote(str(name), safe='')}") or {}
        found = (answer.get("config") or {}).get("node") or {}
        return found.get(name)

    def cluster(self) -> dict:
        """
        The cluster row, which carries the security flag the node token turns on.
        """
        answer = self.get("config/cluster") or {}
        return (answer.get("config") or {}).get("cluster") or {}

    def enforcing_security(self) -> bool:
        """
        Whether Luna is enforcing cluster security, and so whether we must too.

        An answer this cannot read means enforcing: the flag decides whether a node has to
        present a measurement, and reading "off" from a 404 or a moved shape would turn
        attestation off cluster-wide with nothing reporting it.
        """
        held = self.cluster()
        if not isinstance(held, dict) or "security" not in held:
            LOGGER.warning("Luna did not say whether the cluster enforces security, so this "
                           "daemon assumes it does; a node must present a measurement")
            return True
        return bool(held["security"])

    def verify_proof(self, name: str, presented: dict) -> tuple:
        """
        Have Luna verify what a node presents with security on. Gives PROVEN, CHALLENGE
        with the challenge Luna wants signed, or REFUSED with Luna's reason; anything else
        is no verification at all. The token Luna answers a proof with stays here.
        """
        config = luna_config.current()
        uri = f"tpm/{quote(str(name), safe='')}"
        try:
            # Without this daemon's token and without a second try: only what the node
            # presented may count, and a refusal here is Luna's answer, not an expired token.
            answer = self.session.post(
                f"{config.base}/{uri}", json=presented, timeout=luna_config.TIMEOUT,
                verify=config.verify, proxies={"no_proxy": config.host})
        except requests.RequestException as error:
            raise ServiceUnavailable(f"Luna is not answering: {error}") from None
        try:
            said = answer.json()
        except ValueError:
            said = None
        if not isinstance(said, dict):
            said = {}
        if answer.status_code == 401:
            reason = said.get("message")
            if isinstance(reason, dict):
                reason = reason.get("message")
            return nodes.REFUSED, reason if isinstance(reason, str) else ""
        if answer.status_code == 200 and len(said) == 1:
            challenge, token = said.get("challenge"), said.get("token")
            if challenge and isinstance(challenge, str):
                return nodes.CHALLENGE, challenge
            if token and isinstance(token, str):
                return nodes.PROVEN, ""
        raise ServiceUnavailable(f"Luna answered {answer.status_code} for {uri} with neither "
                                 "a challenge, a token nor a refusal")

    def groups(self) -> dict:
        """
        Every group Luna holds.
        """
        answer = self.get("config/group") or {}
        return (answer.get("config") or {}).get("group") or {}

    def networks(self) -> dict:
        """
        Every network Luna holds.
        """
        answer = self.get("config/network") or {}
        return (answer.get("config") or {}).get("network") or {}

    def table_hashes(self) -> dict:
        """
        Luna's per-table hashes, the fallback change trigger. Luna answers only on
        the HA master, so empty is normal here and is not "nothing changed".
        """
        answer = self.get("table/hashes") or {}
        return (answer.get("table") or {}).get("hashes") or {}


_client: LunaClient = LunaClient()


def current() -> LunaClient:
    """
    The Luna client for this process.
    """
    return _client
