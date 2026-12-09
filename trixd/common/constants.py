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
Values that never change while the daemon runs. Only the version is read from
anywhere: the installed package's metadata, once, at import.
"""

__author__      = "Sumit Sharma"
__copyright__   = "Copyright 2026, TrinityX [TRIX Daemon]"
__license__     = "GPL"
__version__     = "1.0"
__maintainer__  = "Sumit Sharma"
__email__       = "sumit.sharma@clustervision.com"
__status__      = "Production"

from importlib import metadata

DAEMON_NAME: str = "trixd"
# The release line. setup.py adds the build number, the commit's time, after it.
DAEMON_RELEASE: str = "1.0"
try:
    DAEMON_VERSION: str = metadata.version(DAEMON_NAME)
except metadata.PackageNotFoundError:
    # Run from a checkout that was never installed, as the tests are.
    DAEMON_VERSION = DAEMON_RELEASE

API_VERSION: str = "v1"
API_PREFIX: str = f"/api/{API_VERSION}"

# The shipped plugin that forwards /api/v1/luna to Luna.
LUNA_PLUGIN: str = "luna"
# No plugin may take these: the daemon serves /api/v1/<name> itself.
RESERVED_PLUGINS: tuple = ("auth", "identity", "system", "docs")
# What the manifest schema publishes for a plugin's name, and what the scaffold writes.
PLUGIN_NAME_PATTERN: str = "^[a-z][a-z0-9-]*$"
# The names a plugin's modules are imported under: the loader's own, then the canonical one
# its modules import each other by.
PLUGIN_MODULE_PREFIXES: tuple = ("trixd_plugin_", "trixd.plugins.")

TOKEN_HEADER: str = "x-access-tokens"

# HS256 is what luna2-daemon signs with, so either daemon accepts the other's tokens.
TOKEN_ALGORITHM_SHARED: str = "HS256"
TOKEN_ALGORITHM_KEYPAIR: str = "EdDSA"
TOKEN_ALGORITHMS: tuple = (TOKEN_ALGORITHM_SHARED, TOKEN_ALGORITHM_KEYPAIR)
DEFAULT_TOKEN_ALGORITHM: str = TOKEN_ALGORITHM_SHARED
# The largest request body this daemon will read. The body is read before any token is
# checked - that is the framework's order, not a choice here - so without a ceiling an
# unauthenticated caller decides how much memory one request costs. Generous against the
# largest body the API itself asks for (a rule document, or one bulk set per node) and
# small against what a caller can otherwise send.
DEFAULT_MAX_BODY: int = 8 * 1024 * 1024
# The largest WebSocket message, which is buffered whole before a plugin sees any of it.
DEFAULT_MAX_MESSAGE: int = 1024 * 1024
MINIMUM_SECRET_LENGTH: int = 32

# Luna reads back id, scope and node; id 0 is the administrator its ini names.
LUNA_CLAIM_ID: str = "id"
LUNA_CLAIM_NODE: str = "node"
LUNA_CLAIM_SCOPE: str = "scope"
LUNA_SCOPE_PROVISION: str = "provision"
LUNA_SUPERUSER_ID: int = 0
# Luna numbers its users from 1, so this one never exists and Luna answers 401.
LUNA_NO_USER_ID: int = -1

TOKEN_KIND_USER: str = "user"
TOKEN_KIND_NODE: str = "node"
TOKEN_KIND_SERVICE: str = "service"
# Where the ini account is known from: trixd.ini itself, never a source or a row.
SOURCE_INI: str = "ini"
SOURCE_LOCAL: str = "local"
TOKEN_KINDS: tuple = (TOKEN_KIND_USER, TOKEN_KIND_NODE, TOKEN_KIND_SERVICE)
# The path variables the gate will bind a node token to. A node endpoint whose path
# carries none of them is refused at load, so this is read in two places and lives here.
NODE_PATH_PARAMS: tuple = ("node", "name", "hostname")

# The ladder, lowest first. A principal with no role holds a token and nothing more.
ROLE_NONE: str = "none"
ROLE_READER: str = "reader"
ROLE_OPERATOR: str = "operator"
ROLE_MANAGER: str = "manager"
ROLES: tuple = (ROLE_NONE, ROLE_READER, ROLE_OPERATOR, ROLE_MANAGER)

# What only the account the ini names may do, as luna2-daemon reserves its rootus
# families. A route may declare it; a principal can never be given it.
ROLE_ROOTUS: str = "rootus"
MINIMUMS: tuple = ROLES + (ROLE_ROOTUS,)

# Good for one exchange, a node's token, and for a user local to trixd alone. It is what a
# row may hold and never a rung: no route's minimum and no group's role can name it.
ROLE_NODE: str = "node"
PRINCIPAL_ROLES: tuple = ROLES + (ROLE_NODE,)

HTTP_VERBS: tuple = ("GET", "POST", "PATCH", "DELETE")

# A hook event is named <source>.<object>.<event>: who publishes it, what it is about,
# and what happened. The daemon checks that shape and nothing else; which events exist
# is the business of whatever publishes them.
HOOK_EVENT_PARTS: int = 3

PLUGIN_STATE_LOADED: str = "loaded"
PLUGIN_STATE_REFUSED: str = "refused"
PLUGIN_STATE_DISABLED: str = "disabled"
