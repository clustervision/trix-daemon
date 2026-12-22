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
The engine and the session factory, with the SQLite pragmas several workers need.
"""

__author__      = "Sumit Sharma"
__copyright__   = "Copyright 2026, TrinityX [TRIX Daemon]"
__license__     = "GPL"
__version__     = "1.0"
__maintainer__  = "Sumit Sharma"
__email__       = "sumit.sharma@clustervision.com"
__status__      = "Production"

import os

from sqlalchemy import create_engine, event
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from trixd.common import logging as trixlog

LOGGER = trixlog.get("db")

BUSY_TIMEOUT_MS: int = 10000

# How many callers can be inside a synchronous handler at once, which is the size of the
# threadpool Starlette runs them in - forty - plus this daemon's own threads: the sweep, the
# task worker and the triggers. The connection pool is sized to it.
#
# Left at the dialect default of five with ten of overflow, the sixteenth caller waited
# pool_timeout seconds and was then refused outright, so a boot storm queued and then
# failed. The timeout is shortened for the same reason: a caller that cannot have a
# connection should be told, not held for half a minute.
#
# The two numbers are set in different places - Starlette's threadpool and this engine - so
# a test reads both at run time and fails if the first outgrows the second. Checked there
# rather than here: the limiter is only readable from inside the event loop, and reading it
# would make anyio a dependency this daemon declares for a start-up warning, when the same
# drift is caught before it ships.
CALLERS: int = 40
OWN_THREADS: int = 8
POOL_TIMEOUT_SECONDS: int = 10

_engine: Engine = None
_factory: sessionmaker = None


def _sqlite_path(url: str) -> str:
    """
    The file behind a SQLite url, so its directory can be made.
    """
    if url.startswith("sqlite:////"):
        return "/" + url[len("sqlite:////"):]
    if url.startswith("sqlite:///"):
        return url[len("sqlite:///"):]
    return ""


@event.listens_for(Engine, "connect")
def _pragmas(dbapi_connection, record) -> None:
    """
    Write-ahead logging and a busy timeout: several threads share one file.
    """
    if dbapi_connection.__class__.__module__.startswith("sqlite3"):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute(f"PRAGMA busy_timeout={BUSY_TIMEOUT_MS}")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()


MIGRATIONS: str = os.path.join(os.path.dirname(os.path.abspath(__file__)), "migrations")


def migrate(url: str) -> str:
    """
    Bring the schema to head. On an empty file that is the initial revision, so no
    separate create path has to be kept in step with the migrations.
    """
    from alembic import command
    from alembic.config import Config

    config = Config()
    config.set_main_option("script_location", MIGRATIONS)
    config.set_main_option("sqlalchemy.url", url)
    command.upgrade(config, "head")
    return MIGRATIONS


def start(url: str) -> Engine:
    """
    Open the database and make sure the schema is present.
    """
    global _engine, _factory
    path = _sqlite_path(url)
    if path and os.path.dirname(path):
        os.makedirs(os.path.dirname(path), exist_ok=True)
    if path:
        # Made for its owner alone; SQLite gives its -wal and -shm files the same mode.
        os.close(os.open(path, os.O_RDWR | os.O_CREAT, 0o600))
    migrate(url)
    _engine = create_engine(url, future=True,
                            pool_size=CALLERS + OWN_THREADS, max_overflow=0,
                            pool_timeout=POOL_TIMEOUT_SECONDS,
                            connect_args={"check_same_thread": False}
                            if url.startswith("sqlite") else {})
    _factory = sessionmaker(bind=_engine, expire_on_commit=False, future=True)
    LOGGER.info("database ready at %s", path or url)
    return _engine


def engine() -> Engine:
    """
    The engine this daemon opened.
    """
    return _engine


def session() -> Session:
    """
    A new session. The caller closes it.
    """
    return _factory()


def scoped():
    """
    Session dependency for a path operation. Its commit runs after the answer has left,
    so a change the next request must see is committed by the handler itself.
    """
    handle = _factory()
    try:
        yield handle
        handle.commit()
    except Exception:
        handle.rollback()
        raise
    finally:
        handle.close()
