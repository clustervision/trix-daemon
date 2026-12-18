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
The fabric plugin: ibnetdiscover's output parsed, one scan shared by every reader, each HCA
named as Luna names its node, the port counters and their severity, and a controller without
InfiniBand answered in words. ibnetdiscover, sysfs, Luna and Prometheus are stood in for.

The captures under tests/unit/ibnetdiscover/ are ibnetdiscover's output; a capture with a
.json beside it is held to the devices and links written there by hand.
"""

__author__      = "Giovanni Lunardi"
__copyright__   = "Copyright 2026, TrinityX [TRIX Daemon]"
__license__     = "GPL"
__version__     = "1.0"
__maintainer__  = "Giovanni Lunardi"
__email__       = "giovanni.lunardi@clustervision.com"
__status__      = "Development"

import glob
import json
import os
import shlex
import sys
import threading
import time
from types import SimpleNamespace

import pytest

import trixd
from tests.unit.test_plugins import Ran
from trixd.common.errors import BackendFailure, BadRequest, ServiceUnavailable
from trixd.plugins.fabric import backend as fabric

CAPTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "ibnetdiscover")
LAB = os.path.join(CAPTURES, "edr-one-switch.txt")
SYNTHETIC = os.path.join(CAPTURES, "two-switches.txt")


def _read(path: str) -> str:
    """
    A capture's text.
    """
    with open(path, encoding="utf-8") as handle:
        return handle.read()


def _sorted(items: list) -> list:
    """
    Devices or links in an order that does not depend on the order they were printed in.
    """
    return sorted(json.dumps(item, sort_keys=True) for item in items)


def _device(root, name: str, link_layer: str) -> None:
    """
    An RDMA device as sysfs shows it: one port and its link layer.
    """
    port = root / name / "ports" / "1"
    port.mkdir(parents=True)
    (port / "link_layer").write_text(f"{link_layer}\n", encoding="utf-8")


@pytest.fixture()
def fabric_here(rig, monkeypatch, tmp_path):
    """
    A controller with an InfiniBand HCA and ib_umad loaded, ibnetdiscover answering `said`
    and counting its runs, and Luna holding `names`.
    """
    sysfs, umad = tmp_path / "sys", tmp_path / "dev"
    _device(sysfs, "mlx5_0", "InfiniBand")
    umad.mkdir()
    (umad / "umad0").write_text("", encoding="utf-8")
    monkeypatch.setattr(fabric, "SYSFS", str(sysfs))
    monkeypatch.setattr(fabric, "UMAD", str(umad))
    state = SimpleNamespace(ran=[], said=Ran(_read(SYNTHETIC)), names={"node001", "node002"},
                            sysfs=sysfs, umad=umad)

    def run(argv, timeout=None, **kwargs):
        """
        The stand-in shell.run: records the argv and its time limit.
        """
        state.ran.append((argv, timeout))
        if isinstance(state.said, Exception):
            raise state.said
        return state.said() if callable(state.said) else state.said

    def nodes():
        """
        Luna's nodes, or Luna away.
        """
        if isinstance(state.names, Exception):
            raise state.names
        return {name: {} for name in state.names}

    monkeypatch.setattr(fabric.shell, "run", run)
    monkeypatch.setattr(fabric, "luna", lambda: SimpleNamespace(nodes=nodes))
    return state


# -- the parser --------------------------------------------------------------------------------


@pytest.mark.parametrize("expected", sorted(glob.glob(os.path.join(CAPTURES, "*.json"))),
                         ids=os.path.basename)
def test_each_capture_parses_to_the_devices_and_links_written_by_hand(expected):
    """
    Each device once with its port count and the fabric's own description, each link once
    from whichever end printed it first, its ends ordered by GUID as the app ordered them.
    """
    want = json.loads(_read(expected))
    devices, links, _ = fabric.parse(_read(expected[:-len(".json")] + ".txt"))
    assert devices and links, "nothing was parsed, so nothing is compared"
    assert _sorted(devices) == _sorted(want["devices"])
    assert _sorted(links) == _sorted(want["links"])


def test_the_lab_capture_meets_both_ends_of_a_link_whatever_zero_a_guid_drops():
    """
    ibnetdiscover prints a port GUID without its leading zero, (8c0eb0300ddcd92), where the
    device's own identifier keeps it, "H-08c0eb0300ddcd92": both are one device.
    """
    devices, links, _ = fabric.parse(_read(LAB))
    assert [one["type"] for one in devices].count("switch") == 1, devices
    assert [one["type"] for one in devices].count("hca") == 2, devices
    assert len(devices) == 3 and len(links) == 2, (devices, links)

    unnamed = fabric.name_devices(devices, {"node001", "node002"})
    known = {one["guid"]: one for one in devices}
    ends = set()
    for link in links:
        a, b = known.get(link["a"]["guid"]), known.get(link["b"]["guid"])
        assert a and b, f"an end of {link} is no device the scan found"
        switch, hca = (link["a"], link["b"]) if a["type"] == "switch" else (link["b"], link["a"])
        assert (link["width"], link["speed"]) == ("4x", "EDR"), link
        ends.add((switch["port"], known[hca["guid"]]["node"], hca["port"]))
    assert ends == {(14, "node001", 1), (16, "node002", 1)}, ends
    assert unnamed == 0 and known["08c0eb0300ddcd92"]["node"] == "node002", devices


def test_a_guid_is_one_device_however_many_zeros_and_prefixes_it_was_printed_with():
    """
    The one form both ends are put into before they meet.
    """
    assert {fabric.guid(text) for text in ("08c0eb0300ddcd92", "8c0eb0300ddcd92",
                                           "0x8c0eb0300ddcd92", "0x08c0eb0300ddcd92")} == \
        {"08c0eb0300ddcd92"}


# -- a controller without InfiniBand ------------------------------------------------------------


@pytest.mark.parametrize("devices", [[], ["irdma0", "irdma1"]])
def test_without_infiniband_the_answer_says_so_and_nothing_runs(fabric_here, devices,
                                                                 tmp_path, monkeypatch):
    """
    An empty sysfs class, and RDMA Ethernet adapters only (an Intel X722 registers there
    through irdma): 200 with the sentence, empty lists, and no ibnetdiscover started.
    """
    sysfs = tmp_path / "ethernet-only"
    sysfs.mkdir()
    for name in devices:
        _device(sysfs, name, "Ethernet")
    monkeypatch.setattr(fabric, "SYSFS", str(sysfs))
    backend = fabric.Backend()

    topology, ports = backend.topology(), backend.ports()

    assert fabric_here.ran == [], "ibnetdiscover ran on a controller with no fabric"
    for answer in (topology, ports):
        assert len(answer["why"]) == 1 and "No InfiniBand hardware" in answer["why"][0], answer
    assert topology["devices"] == [] and topology["links"] == [] and ports["ports"] == []
    assert topology["technology"] == ports["technology"] == "", (topology, ports)
    if devices:
        assert "irdma0, irdma1 are Ethernet adapters" in topology["why"][0], topology


def test_hardware_without_ib_umad_names_the_module_and_nothing_runs(fabric_here):
    """
    The HCA is there and its umad device is not: the module is what to load.
    """
    os.remove(fabric_here.umad / "umad0")
    answer = fabric.Backend().topology()
    assert fabric_here.ran == []
    assert "ib_umad" in answer["why"][0] and answer["devices"] == [], answer


def test_an_omni_path_adapter_is_named_and_nothing_runs(fabric_here, tmp_path, monkeypatch):
    """
    hfi1_0 reports an InfiniBand link layer and umad is there, but ibnetdiscover cannot read
    an Omni-Path fabric: no scan, empty lists, the sentence, and the technology named.
    """
    sysfs = tmp_path / "omni-path"
    _device(sysfs, "hfi1_0", "InfiniBand")
    monkeypatch.setattr(fabric, "SYSFS", str(sysfs))
    backend = fabric.Backend()

    topology, ports = backend.topology(), backend.ports()

    assert fabric_here.ran == [], "ibnetdiscover ran on an Omni-Path fabric"
    assert topology["devices"] == [] and topology["links"] == [] and ports["ports"] == []
    for answer in (topology, ports):
        assert answer["why"] == [
            "This controller has an Omni-Path adapter (hfi1_0). The fabric plugin reads "
            "InfiniBand fabrics only for now, so it does not scan here."], answer
        assert answer.get("technology") == "omni-path", answer


@pytest.mark.parametrize("capture", [LAB, SYNTHETIC], ids=os.path.basename)
def test_an_infiniband_fabric_is_named_as_such(fabric_here, monkeypatch, capture):
    """
    The captures are InfiniBand fabrics, scanned and answered as one by both routes.
    """
    fabric_here.said = Ran(_read(capture))
    monkeypatch.setattr(fabric, "registry", lambda: SimpleNamespace(get=lambda name: None))
    backend = fabric.Backend()
    topology, ports = backend.topology(), backend.ports()
    assert topology["devices"] and ports["ports"], (topology, ports)
    assert (topology.get("technology"), ports.get("technology")) == ("infiniband", "infiniband")


def test_a_controller_without_infiniband_is_answered_over_http(rig, client, headers,
                                                               monkeypatch, tmp_path):
    """
    The routes as a client reaches them, with the plugin loaded: 200 and the sentence.
    """
    from trixd.core.plugins import loader

    assert loader.load(rig, "fabric").state == "loaded"
    loaded = sys.modules["trixd_plugin_fabric.backend"]
    monkeypatch.setattr(loaded, "SYSFS", str(tmp_path / "none"))
    monkeypatch.setattr(loaded.shell, "run", lambda *args, **kwargs: pytest.fail("ran"))
    for path in ("topology", "ports"):
        answer = client.get(f"/api/v1/fabric/{path}", headers=headers)
        assert answer.status_code == 200, answer.text
        assert "No InfiniBand hardware" in answer.json()["why"][0], answer.text


# -- one scan for every reader ----------------------------------------------------------------


def test_many_readers_at_once_start_one_scan(fabric_here, monkeypatch):
    """
    Fifty readers of a controller that has scanned nothing yet: one ibnetdiscover run, and
    every reader answered from it. At least two readers are inside the plugin while the scan
    runs, or this proves nothing about sharing it.
    """
    arrived, overlapped = [], []
    real = fabric.technology

    def arriving():
        """
        Count the reader in before it reaches the scan.
        """
        arrived.append(1)
        return real()

    def slow():
        """
        The scan, held open until a second reader is waiting on it.
        """
        deadline = time.monotonic() + 5
        while len(arrived) < 2 and time.monotonic() < deadline:
            time.sleep(0.01)
        overlapped.append(len(arrived))
        time.sleep(0.2)
        return Ran(_read(SYNTHETIC))

    monkeypatch.setattr(fabric, "technology", arriving)
    fabric_here.said = slow
    backend, answers, failures = fabric.Backend(), [], []

    def read():
        """
        One reader.
        """
        try:
            answers.append(backend.topology())
        except Exception as error:  # collected, so a failure is asserted rather than lost
            failures.append(error)

    threads = [threading.Thread(target=read) for _ in range(50)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(30)

    assert overlapped and overlapped[0] >= 2, f"no reader overlapped the scan: {overlapped}"
    assert failures == [], failures
    assert len(fabric_here.ran) == 1, f"{len(fabric_here.ran)} scans for one fabric"
    assert len(answers) == 50 and all(one["devices"] for one in answers)


def test_a_stale_scan_is_answered_while_one_reader_refreshes_it(fabric_here):
    """
    Once something is held, a reader never waits on another's scan: it is answered what is
    held, said to be refreshing.
    """
    backend = fabric.Backend()
    first = backend.topology()
    made, _, when = backend.scans.held
    backend.scans.held = (made, time.monotonic() - 3600, when)
    started, release = threading.Event(), threading.Event()

    def blocked():
        """
        The refresh, held open until the test has read.
        """
        started.set()
        release.wait(10)
        return Ran(_read(LAB))

    fabric_here.said = blocked
    refresher = threading.Thread(target=backend.topology)
    refresher.start()
    assert started.wait(5), "the refresh never started"
    meanwhile = backend.topology()
    release.set()
    refresher.join(10)

    assert meanwhile.get("refreshing") is True, meanwhile
    assert meanwhile["devices"] == first["devices"] and meanwhile["age"] >= 3600
    assert len(fabric_here.ran) == 2
    assert len(backend.topology()["devices"]) == 3, "the refresh was not held"


def test_a_failed_scan_is_held_and_answered_without_running_again(fabric_here):
    """
    A dark fabric costs one run per fresh_for, whatever the number of readers.
    """
    fabric_here.said = Ran("", 1, "ibwarn: mad_rpc_open_port: can't open UMAD port")
    backend = fabric.Backend()
    for _ in range(3):
        with pytest.raises(BackendFailure, match="exited 1"):
            backend.topology()
    assert len(fabric_here.ran) == 1


def test_a_reader_waits_for_the_first_scan_no_longer_than_its_bound():
    """
    With nothing held, a reader waits for the scan under way, and gives up at its bound.
    """
    held, release = fabric.Held("fabric scan"), threading.Event()
    maker = threading.Thread(target=held.get, args=(lambda: release.wait(10), 60, 60))
    maker.start()
    time.sleep(0.1)
    try:
        started = time.monotonic()
        with pytest.raises(BackendFailure, match="did not finish within 0.3s"):
            held.get(lambda: pytest.fail("a second scan was started"), 60, 0.3)
        assert time.monotonic() - started < 2
    finally:
        release.set()
        maker.join(10)


def test_a_scan_that_outlasts_its_timeout_or_is_not_installed_is_502(rig, client, headers,
                                                                    monkeypatch, tmp_path):
    """
    The real shell runner, a real command: one that sleeps past `timeout`, and one that is
    not there. Each is a 502 in words, never a hang.
    """
    from trixd.core.plugins import loader
    from trixd.core.plugins.registry import current as registry
    from trixd.utils import declarations

    assert loader.load(rig, "fabric").state == "loaded"
    loaded = sys.modules["trixd_plugin_fabric.backend"]
    sysfs, umad = tmp_path / "sys", tmp_path / "dev"
    _device(sysfs, "mlx5_0", "InfiniBand")
    umad.mkdir()
    (umad / "umad0").write_text("", encoding="utf-8")
    monkeypatch.setattr(loaded, "SYSFS", str(sysfs))
    monkeypatch.setattr(loaded, "UMAD", str(umad))

    declarations.write("fabric", "config", "", {
        "discover": f"{shlex.quote(sys.executable)} -c 'import time; time.sleep(30)'",
        "timeout": 1})
    started = time.monotonic()
    slow = client.get("/api/v1/fabric/topology", headers=headers)
    assert slow.status_code == 502 and "did not finish within 1s" in slow.text, slow.text
    assert time.monotonic() - started < 10

    registry().get("fabric").backend.scans.held = None
    declarations.write("fabric", "config", "", {"discover": str(tmp_path / "ibnetdiscover")})
    missing = client.get("/api/v1/fabric/topology", headers=headers)
    assert missing.status_code == 502 and "is not installed" in missing.text, missing.text


def test_the_scan_runs_the_configured_command_as_an_argument_list(fabric_here):
    """
    discover is split as a shell would split it, and never handed to one; timeout bounds it.
    """
    backend = fabric.Backend()
    backend.config({"discover": "/usr/sbin/ibnetdiscover -C 'mlx5_0' -P 1", "timeout": 90})
    backend.topology()
    assert fabric_here.ran == [(["/usr/sbin/ibnetdiscover", "-C", "mlx5_0", "-P", "1"], 90)]
    with pytest.raises(BadRequest, match="at least 1"):
        backend.config({"fresh_for": 0})


# -- names, as Luna holds them ----------------------------------------------------------------


@pytest.mark.parametrize("description, names, node", [
    ("node001 mlx5_0", {"node001", "node0011"}, "node001"),
    ("node001.cluster mlx5_0", {"node001"}, "node001"),
    ("node001 mlx5_0", {"node001.cluster"}, "node001.cluster"),
    ("node001 mlx5_0", {"node001.cluster", "node001.ib"}, ""),
    ("node001 mlx5_0", {"node001", "node001.ib"}, "node001"),
    ("controller1 mlx5_0", {"node001"}, ""),
    ("", {"node001"}, ""),
])
def test_an_hca_is_named_by_luna_s_name_and_never_by_one_of_two(description, names, node):
    """
    The exact name wins; else the one Luna name sharing the short form. Two candidates name
    nothing: taking the first is how one node's data was handed to another.
    """
    devices = [{"type": "hca", "description": description, "node": ""},
               {"type": "switch", "description": "node001 switch", "node": ""}]
    unnamed = fabric.name_devices(devices, names)
    assert devices[0]["node"] == node and devices[1]["node"] == "", devices
    assert unnamed == (0 if node else 1)


def test_luna_away_still_answers_the_topology_and_says_why(fabric_here):
    """
    The fabric is the fabric without Luna: answered, every node empty, the reason in `why`.
    """
    fabric_here.names = ServiceUnavailable("Luna is not answering")
    answer = fabric.Backend().topology()
    assert answer["devices"], answer
    assert all(one["node"] == "" for one in answer["devices"]), answer
    assert answer["unmapped"] == 3 and "Luna is not answering" in answer["why"][0], answer


# -- the ports and their counters --------------------------------------------------------------


def _prometheus(monkeypatch, answers=None, away: str = "", module=fabric):
    """
    The prometheus plugin loaded, answering each of the two queries with its samples, or away,
    as `module` finds it: the plugin as imported here, or as the loader loaded it.
    """
    asked = []

    def instant(query):
        """
        The samples for one query: the delta's when it subtracts the hour before.
        """
        asked.append(query)
        if away:
            raise BackendFailure(away)
        return (answers or {}).get("delta" if "offset 1h" in query else "total", [])

    entry = SimpleNamespace(state="loaded", backend=SimpleNamespace(instant=instant))
    monkeypatch.setattr(module, "registry",
                        lambda: SimpleNamespace(get=lambda name: entry if name == "prometheus"
                                                else None))
    return asked


def _sample(name: str, guid: str, port: str, value: str) -> dict:
    """
    One sample as Prometheus answers an instant query.
    """
    return {"metric": {"metric_name": f"infiniband_hca_port_{name}", "guid": guid,
                       "port": port}, "value": [1765894931.0, value]}


def test_each_port_carries_its_non_zero_counters_with_the_app_s_severity(fabric_here,
                                                                          monkeypatch):
    """
    The five series, a total as warning and a rise over the hour as danger; zero and a fall
    left out; a non-integer sample kept rather than dropping every counter; and a GUID label
    without its leading zero reaching the device that has one.
    """
    fabric_here.said = Ran(_read(LAB))
    asked = _prometheus(monkeypatch, {
        "total": [_sample("symbol_error_total", "0x58a2e10300c94450", "1", "14"),
                  _sample("receive_errors_total", "0x58a2e10300c94450", "1", "0"),
                  _sample("local_link_integrity_errors_total", "0x8c0eb0300ddcd92", "1", "2.5"),
                  _sample("receive_constraint_errors_total", "0xec0d9a0300ee6940", "14", "1"),
                  _sample("transmit_constraint_errors_total", "0x58a2e10300c94450", "1", "7")],
        "delta": [_sample("symbol_error_total", "0x58a2e10300c94450", "1", "3"),
                  _sample("transmit_constraint_errors_total", "0x58a2e10300c94450", "1", "-7")]})

    answer = fabric.Backend().ports()

    assert len(asked) == 2 and all(f"infiniband_hca_port_{name}" in asked[0] for name in (
        "symbol_error_total", "receive_errors_total", "local_link_integrity_errors_total",
        "receive_constraint_errors_total", "transmit_constraint_errors_total")), asked
    by_end = {(one["node"], one["guid"], one["port"]): one for one in answer["ports"]}
    assert len(by_end) == 4, by_end
    node002 = by_end[("node002", "08c0eb0300ddcd92", 1)]
    assert node002["counters"] == [
        {"metric": "local_link_integrity_errors_total", "value": 2.5, "severity": "warning"}], \
        node002
    assert by_end[("node001", "58a2e10300c94450", 1)]["counters"] == [
        {"metric": "symbol_error_total", "value": 14, "severity": "warning"},
        {"metric": "transmit_constraint_errors_total", "value": 7, "severity": "warning"},
        {"metric": "delta_1h_symbol_error_total", "value": 3, "severity": "danger"}]
    switch = by_end[("", "ec0d9a0300ee6940", 14)]
    assert switch["peer"] == {"guid": "58a2e10300c94450", "port": 1}, switch
    assert (switch["state"], switch["width"], switch["speed"]) == ("up", "4x", "EDR")
    assert answer["counters_from"] == "prometheus" and answer["degraded"] == ""


def test_nodes_narrows_the_ports_to_the_named_nodes(fabric_here, monkeypatch):
    """
    ?nodes=a,b: the ports Luna's names were given to, and no others.
    """
    _prometheus(monkeypatch)
    answer = fabric.Backend().ports(nodes="node002,node999")
    assert [(one["node"], one["port"]) for one in answer["ports"]] == [("node002", 1)], answer


def test_counters_reach_an_hca_port_by_its_port_guid(fabric_here, monkeypatch):
    """
    The exporter labels a counter with the port GUID. node001's ports have their own,
    b8cef60300a1b2c5 and c6, apart from its device's c4: each counter still reaches its port,
    and the answer keeps its shape.
    """
    _prometheus(monkeypatch, {"total": [
        _sample("symbol_error_total", "0xb8cef60300a1b2c5", "1", "5"),
        _sample("receive_errors_total", "0xb8cef60300a1b2c6", "2", "4")]})

    answer = fabric.Backend().ports(nodes="node001")

    by_port = {one["port"]: one for one in answer["ports"]}
    assert by_port[1]["counters"] == [
        {"metric": "symbol_error_total", "value": 5, "severity": "warning"}], by_port
    assert by_port[2]["counters"] == [
        {"metric": "receive_errors_total", "value": 4, "severity": "warning"}], by_port
    assert {one["guid"] for one in answer["ports"]} == {"b8cef60300a1b2c4"}
    assert set(by_port[1]) == {"guid", "port", "node", "state", "width", "speed", "peer",
                               "counters"}, by_port[1]


def test_counted_answers_only_the_ports_with_a_counter(fabric_here, rig, client, headers,
                                                       monkeypatch):
    """
    ?counted=true over HTTP, as the InfiniBand app asks: the one port with a counter, of the
    four the lab fabric links; without it, all four.
    """
    from trixd.core.plugins import loader

    assert loader.load(rig, "fabric").state == "loaded"
    loaded = sys.modules["trixd_plugin_fabric.backend"]
    monkeypatch.setattr(loaded, "SYSFS", fabric.SYSFS)
    monkeypatch.setattr(loaded, "UMAD", fabric.UMAD)
    monkeypatch.setattr(loaded, "luna", fabric.luna)
    fabric_here.said = Ran(_read(LAB))
    _prometheus(monkeypatch, {"total": [
        _sample("symbol_error_total", "0x58a2e10300c94450", "1", "14")]}, module=loaded)

    every = client.get("/api/v1/fabric/ports", headers=headers)
    counted = client.get("/api/v1/fabric/ports?counted=true", headers=headers)

    assert every.status_code == 200 and len(every.json()["ports"]) == 4, every.text
    assert counted.status_code == 200, counted.text
    assert [(one["node"], one["port"]) for one in counted.json()["ports"]] == \
        [("node001", 1)], counted.text


def test_ports_say_how_old_their_scan_is_as_topology_does(fabric_here, monkeypatch):
    """
    scanned_at, age and refreshing, from the one held scan; and empty where nothing can scan.
    """
    _prometheus(monkeypatch)
    backend = fabric.Backend()
    backend.topology()
    made, _, _ = backend.scans.held
    backend.scans.held = (made, time.monotonic() - 30, "2026-12-16T14:02:11Z")

    ports, topology = backend.ports(), backend.topology()

    seen = {key: ports.get(key) for key in ("scanned_at", "age", "refreshing")}
    assert seen == {key: topology[key] for key in seen}, (seen, topology)
    assert seen["scanned_at"] == "2026-12-16T14:02:11Z" and seen["age"] >= 30, seen
    monkeypatch.setattr(fabric, "technology", lambda: ("", "No InfiniBand hardware was found."))
    dark = backend.ports()
    assert {key: dark.get(key) for key in seen} == \
        {"scanned_at": "", "age": 0, "refreshing": False}, dark


@pytest.mark.parametrize("loaded", [False, True])
def test_without_prometheus_the_ports_are_answered_and_the_reason_said(fabric_here,
                                                                       monkeypatch, loaded):
    """
    The prometheus plugin unplugged, or Prometheus away: states answered, no counters,
    `degraded` saying why, never a 5xx.
    """
    if loaded:
        _prometheus(monkeypatch, away="Prometheus is not answering: refused")
    else:
        monkeypatch.setattr(fabric, "registry", lambda: SimpleNamespace(get=lambda name: None))
    answer = fabric.Backend().ports()
    assert answer["ports"] and all(one["counters"] == [] for one in answer["ports"]), answer
    assert answer["counters_from"] == ""
    assert ("refused" if loaded else "not loaded") in answer["degraded"], answer


# -- what the manifest promises -----------------------------------------------------------------


def test_every_fabric_read_admits_a_reader_and_its_settings_are_rootus():
    """
    Read from the shipped manifest, so a route added later is held to the same.
    """
    from trixd.core.plugins import manifest as manifests

    path = os.path.join(os.path.dirname(trixd.__file__), "plugins", "fabric", "manifest.yaml")
    endpoints = manifests.parse(manifests.read_yaml(path)).endpoints
    reads = [one for one in endpoints if one.methods == ["GET"]]
    writes = [one for one in endpoints if one.methods != ["GET"]]
    assert len(reads) == 3 and writes, [one.path for one in endpoints]
    assert all(one.minimum == "reader" and not one.public for one in reads)
    assert [(one.path, one.minimum) for one in writes] == [("config", "rootus")]
    assert not any(one.replicate or one.forward for one in endpoints)
