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
The InfiniBand fabric as this controller's own HCA sees it: one ibnetdiscover run, held in
memory and shared by every reader, with each HCA named as Luna names its node.
"""

__author__      = "Giovanni Lunardi"
__copyright__   = "Copyright 2026, TrinityX [TRIX Daemon]"
__license__     = "GPL"
__version__     = "1.0"
__maintainer__  = "Giovanni Lunardi"
__email__       = "giovanni.lunardi@clustervision.com"
__status__      = "Development"

import glob
import math
import os
import re
import shlex
import threading
import time
from datetime import datetime, timezone

from trixd.common import logging as trixlog
from trixd.common.constants import PLUGIN_STATE_LOADED
from trixd.common.errors import BackendFailure, BadRequest, TrixdError
from trixd.core.plugins.registry import current as registry
from trixd.plugins.luna import config as luna_config
from trixd.plugins.luna.client import current as luna
from trixd.utils import declarations, shell

LOGGER = trixlog.get("fabric")

PLUGIN: str = "fabric"

DEFAULT_CONFIG: dict = {
    "discover": "/usr/sbin/ibnetdiscover",
    "timeout": 60,
    "fresh_for": 60,
}

SYSFS: str = "/sys/class/infiniband"
UMAD: str = "/dev/infiniband"
# An Omni-Path adapter registers under SYSFS as hfi1_0 and reports an InfiniBand link layer,
# but ibnetdiscover cannot read its fabric.
OMNI_PATH: str = "hfi1"

# A reader that finds nothing held waits for the scan, and then for the Luna read that names
# its devices: two tries, as the luna client makes them.
NAMES_WAIT: int = 2 * luna_config.TIMEOUT

# The counters, read through the prometheus plugin and asked for by name, as alertmanager
# asks for its alerts: unplugging it unplugs the counters, and nothing else here.
SOURCE: str = "prometheus"
COUNTERS_FRESH_FOR: int = 30
COUNTERS_WAIT: int = 60       # two instant queries of at most 20 s each, and a scheme retry
SAY_DEGRADED_EVERY: int = 3600
PREFIX: str = "infiniband_hca_port_"
DELTA: str = "delta_1h_"
SERIES: tuple = ("infiniband_hca_port_symbol_error_total",
                 "infiniband_hca_port_receive_errors_total",
                 "infiniband_hca_port_local_link_integrity_errors_total",
                 "infiniband_hca_port_receive_constraint_errors_total",
                 "infiniband_hca_port_transmit_constraint_errors_total")
_NAMED = ("label_replace({__name__=~'" + "|".join(SERIES) + "'}{offset}, "
          "'metric_name', '$1', '__name__', '(.+)')")
QUERIES: dict = {
    "": "max by (metric_name, guid, port) (" + _NAMED.replace("{offset}", "") + ")",
    DELTA: "max by (metric_name, guid, port) ((" + _NAMED.replace("{offset}", "") + "- "
           + _NAMED.replace("{offset}", " offset 1h") + "))",
}

# One device line and one port line of ibnetdiscover's topology file. Only switches and
# HCAs, each named by its "S-" or "H-" identifier; a port line belongs to the device above.
# An HCA port's own GUID follows its number in brackets; a switch port has none of its own.
DEVICE = re.compile(r'(Switch|Ca)\s+([0-9]+)\s+"([SH])-([0-9a-z]+)".*#.*"(.*)"')
PORT = re.compile(r'\[([0-9]+)\](?:\(([0-9a-f]+)\))?.*"([SH])-([0-9a-z]+)"'
                  r'.*\[([0-9]+)\](?:\(([0-9a-f]+)\))?.*#.*"(.*)"')
LINK = re.compile(r"\s([0-9]+x)([A-Za-z0-9]+)\s*$")
TYPES: dict = {"S": "switch", "H": "hca"}


def guid(text: str) -> str:
    """
    A GUID as sixteen hex digits. ibnetdiscover drops a leading zero where it prints a port
    GUID, and the exporter labels one with 0x, so both ends are written alike before they meet.
    """
    return format(int(text, 16), "016x")


def parse(text: str) -> tuple:
    """
    (devices, links, port GUIDs) from ibnetdiscover's output. Each link once, its ends
    ordered by GUID; {(device GUID, port): port GUID} for each port that prints its own.
    """
    devices, links, ports, current = {}, {}, {}, None
    for line in text.splitlines():
        found = DEVICE.match(line)
        if found:
            current = guid(found.group(4))
            devices[current] = {"guid": current, "type": TYPES[found.group(3)],
                                "description": found.group(5), "node": "",
                                "ports": int(found.group(2))}
            continue
        if not line.startswith("["):
            current = None
            continue
        found = PORT.match(line) if current else None
        if not found:
            continue
        here = (current, int(found.group(1)))
        there = (guid(found.group(4)), int(found.group(5)))
        for end, printed in ((here, found.group(2)), (there, found.group(6))):
            if printed:
                ports[end] = guid(printed)
        ends = sorted([here, there], reverse=True)
        if tuple(ends) not in links:
            speed = LINK.search(line)
            links[tuple(ends)] = {"a": {"guid": ends[0][0], "port": ends[0][1]},
                                  "b": {"guid": ends[1][0], "port": ends[1][1]},
                                  "width": speed.group(1) if speed else "",
                                  "speed": speed.group(2) if speed else ""}
    return list(devices.values()), list(links.values()), ports


def name_devices(devices: list, names) -> int:
    """
    Give each HCA the Luna name its NodeDescription starts with, and answer how many have none.
    The exact name wins; else the one Luna name sharing its short form, never one of two.
    """
    shorts = {}
    for name in names:
        shorts.setdefault(name.split(".")[0], []).append(name)
    unnamed = 0
    for device in devices:
        if device["type"] != "hca":
            continue
        first = device["description"].split(" ")[0]
        found = [first] if first in names else shorts.get(first.split(".")[0], []) if first else []
        device["node"] = found[0] if len(found) == 1 else ""
        unnamed += not device["node"]
    return unnamed


def technology() -> tuple:
    """
    (the fabric this controller has: "infiniband", "omni-path" or "", why it cannot be
    scanned in words or "" when it can). Read from sysfs, with nothing run: an RDMA Ethernet
    adapter registers under the same class. A reader for another fabric is added here.
    """
    devices = sorted(glob.glob(os.path.join(SYSFS, "*")))
    omni_path = [os.path.basename(d) for d in devices
                 if os.path.basename(d).startswith(OMNI_PATH)]
    if omni_path:
        return "omni-path", (f"This controller has an Omni-Path adapter ({', '.join(omni_path)}). "
                             f"The fabric plugin reads InfiniBand fabrics only for now, so it "
                             f"does not scan here.")
    if not any(_infiniband(device) for device in devices):
        said = "No InfiniBand hardware was found on this controller, so there is no fabric to scan."
        if devices:
            said += (f" The RDMA devices {', '.join(os.path.basename(d) for d in devices)} "
                     f"are Ethernet adapters, which carry no fabric.")
        return "", said
    if not glob.glob(os.path.join(UMAD, "umad*")):
        return "infiniband", ("InfiniBand hardware is present, but the ib_umad module is not "
                              "loaded, so the fabric cannot be scanned.")
    return "infiniband", ""


def _infiniband(device: str) -> bool:
    """
    Whether one of the device's ports has an InfiniBand link layer.
    """
    for port in glob.glob(os.path.join(device, "ports", "*", "link_layer")):
        try:
            with open(port, encoding="utf-8") as handle:
                if handle.read().strip() == "InfiniBand":
                    return True
        except OSError:
            continue
    return False


def _number(value: str):
    """
    A sample's value, as an integer where it is one; None where it is not a finite number.
    """
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return int(number) if number.is_integer() else number


class Held:
    """
    One result and when it was made, made again by one caller at a time once it is older
    than asked. The others are answered what is held meanwhile, or, while nothing is held
    yet, wait for the caller making it. A failure is held like a result.
    """

    def __init__(self, what: str) -> None:
        """
        Nothing held yet. `what` names the work in a refusal.
        """
        self.what = what
        self.making = threading.Lock()
        self.held = None   # (the result or the failure, monotonic time, the time in UTC)

    def get(self, make, fresh_for: float, wait: float) -> tuple:
        """
        (result, when it was made, its age in seconds, whether a newer one is being made).
        """
        held, refreshing = self.held, False
        if held is None or time.monotonic() - held[1] >= fresh_for:
            if held is not None:
                got = self.making.acquire(blocking=False)
            elif not self.making.acquire(timeout=wait):
                raise BackendFailure(f"the {self.what} under way did not finish within {wait}s")
            else:
                got = True
            if got:
                try:
                    held = self.held
                    if held is None or time.monotonic() - held[1] >= fresh_for:
                        held = self._make(make)
                finally:
                    self.making.release()
            refreshing = not got
        made, at, when = held
        if isinstance(made, TrixdError):
            raise type(made)(made.message)
        return made, when, int(time.monotonic() - at), refreshing

    def _make(self, make) -> tuple:
        """
        Run `make` and hold what it answered, or how it failed.
        """
        try:
            made = make()
        except TrixdError as error:  # held, so a failing scan costs one run per fresh_for
            made = error
        except Exception:  # a defect: held the same way, with its trace in the journal
            LOGGER.exception("the %s failed", self.what)
            made = BackendFailure(f"the {self.what} failed; the reason is in the journal")
        self.held = (made, time.monotonic(),
                     datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
        return self.held


class Backend:
    """
    The fabric's topology and port state, from the scan held for every reader.
    """

    def __init__(self) -> None:
        """
        Nothing scanned and no counters read yet.
        """
        self.scans = Held("fabric scan")
        self.counters = Held("counter read")
        self.said_degraded = 0.0

    def config(self, body: dict = None) -> dict:
        """
        The command the scan runs, its time limit, and how long a scan is answered from memory.
        """
        if body:
            for key in ("timeout", "fresh_for"):
                if body.get(key) is not None and body[key] < 1:
                    raise BadRequest(f"{key} is a number of seconds, at least 1")
            return declarations.merge(PLUGIN, "config", "", body, DEFAULT_CONFIG)
        return declarations.read(PLUGIN, "config", "", DEFAULT_CONFIG)

    def topology(self) -> dict:
        """
        The devices and links of the held scan.
        """
        fabric, why = technology()
        if why:
            return {"technology": fabric, "why": [why], "scanned_at": "", "age": 0,
                    "refreshing": False, "unmapped": 0, "devices": [], "links": []}
        scan, when, age, refreshing = self._scan()
        return {"technology": fabric, "why": scan["why"], "scanned_at": when, "age": age,
                "refreshing": refreshing, "unmapped": scan["unmapped"],
                "devices": scan["devices"], "links": scan["links"]}

    def ports(self, nodes: str = "", counted: bool = False) -> dict:
        """
        Each linked port of the held scan with its non-zero counters, or the named nodes'
        ports, or with `counted` only the ports that have a counter.
        """
        fabric, why = technology()
        if why:
            return {"technology": fabric, "why": [why], "scanned_at": "", "age": 0,
                    "refreshing": False, "counters_from": "", "degraded": "", "ports": []}
        scan, when, age, refreshing = self._scan()
        counters, degraded = self.counters.get(self._counters, COUNTERS_FRESH_FOR,
                                               COUNTERS_WAIT)[0]
        wanted = {name for name in (nodes or "").split(",") if name}
        answered = []
        for key, port in scan["ports"]:
            found = counters.get(key, [])
            if (counted and not found) or (wanted and port["node"] not in wanted):
                continue
            answered.append({**port, "counters": found})
        return {"technology": fabric, "why": scan["why"], "scanned_at": when, "age": age,
                "refreshing": refreshing, "counters_from": "" if degraded else SOURCE,
                "degraded": degraded, "ports": answered}

    def _scan(self) -> tuple:
        """
        The held scan, made again where it is older than fresh_for.
        """
        settings = {**DEFAULT_CONFIG, **self.config()}
        return self.scans.get(lambda: scanned(settings), settings["fresh_for"],
                              settings["timeout"] + NAMES_WAIT)

    def _counters(self) -> tuple:
        """
        ({(port GUID, port): counters}, "") from Prometheus, or ({}, why there are none).
        """
        entry = registry().get(SOURCE)
        backend = entry.backend if entry and entry.state == PLUGIN_STATE_LOADED else None
        if backend is None:
            return {}, "The prometheus plugin is not loaded, so no port counters are read."
        try:
            answers = {prefix: backend.instant(query) for prefix, query in QUERIES.items()}
        except BackendFailure as error:
            if time.monotonic() - self.said_degraded > SAY_DEGRADED_EVERY:
                self.said_degraded = time.monotonic()
                LOGGER.warning("answering the ports without counters: %s", error)
            return {}, f"Prometheus did not answer, so no port counters are read: {error}"
        return counted(answers), ""


def scanned(settings: dict) -> dict:
    """
    One ibnetdiscover run, parsed, with each HCA named as Luna names its node.
    """
    argv = shlex.split(settings["discover"])
    result = shell.run(argv, timeout=settings["timeout"])
    if not result.ok:
        LOGGER.error("%s exited %s: %s", argv[0], result.code, result.err or result.out)
        raise BackendFailure(f"{argv[0]} exited {result.code}; the reason is in the journal")
    devices, links, port_guids = parse(result.out)
    why = []
    try:
        names = set(luna().nodes())
    except TrixdError as error:
        names = set()
        why.append(f"The node names could not be read from Luna, so no device carries one: "
                   f"{error}")
    unmapped = name_devices(devices, names)
    node = {device["guid"]: device["node"] for device in devices}
    # Each port with the key its counters are found by: the exporter labels them by the port
    # GUID, which an older HCA does not share with its device; a switch port has the switch's.
    ports = []
    for link in links:
        for end, peer in (("a", "b"), ("b", "a")):
            at = (link[end]["guid"], link[end]["port"])
            ports.append(((port_guids.get(at, at[0]), at[1]),
                          {"guid": at[0], "port": at[1], "node": node.get(at[0], ""),
                           "state": "up", "width": link["width"], "speed": link["speed"],
                           "peer": dict(link[peer])}))
    LOGGER.info("scanned the fabric: %d devices, %d links, %d HCAs without a Luna name",
                len(devices), len(links), unmapped)
    return {"why": why, "unmapped": unmapped, "devices": devices, "links": links,
            "ports": ports}


def counted(answers: dict) -> dict:
    """
    {(port GUID, port): [counter]} from the two queries' samples, each above zero with its
    severity: a delta over the last hour is danger, a total is warning.
    """
    counters = {}
    for prefix, samples in answers.items():
        for sample in samples:
            labels = sample.get("metric") or {}
            value = _number((sample.get("value") or [None, None])[1])
            try:
                key = (guid(labels["guid"]), int(labels["port"]))
                metric = prefix + labels["metric_name"].replace(PREFIX, "", 1)
            except (KeyError, ValueError):
                continue
            if value is not None and value > 0:
                counters.setdefault(key, []).append(
                    {"metric": metric, "value": value,
                     "severity": "danger" if metric.startswith("delta_1h") else "warning"})
    return counters
