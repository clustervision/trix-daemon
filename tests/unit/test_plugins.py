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
The five plugin backends. Every test here stubs obol, systemctl and Luna.
"""

__author__      = "Sumit Sharma"
__copyright__   = "Copyright 2026, TrinityX [TRIX Daemon]"
__license__     = "GPL"
__version__     = "1.0"
__maintainer__  = "Sumit Sharma"
__email__       = "sumit.sharma@clustervision.com"
__status__      = "Production"

import json
import logging
import os
import threading
import time
from types import SimpleNamespace

import pytest

from trixd.common.constants import API_PREFIX
from trixd.common.errors import BadRequest, NotFound
from trixd.utils import files


class Ran:
    """
    What a stubbed command answered, in the shape shell.Result has.
    """

    def __init__(self, out: str = "", code: int = 0, err: str = "") -> None:
        """
        Hold what the stubbed command answered.
        """
        self.out = out
        self.err = err
        self.code = code
        self.ok = code == 0


def test_the_directory_renames_the_389ds_member_attribute(rig, monkeypatch):
    """
    The users application reads member; 389ds calls it uniqueMember.
    """
    from trixd.plugins.directory import backend as directory

    monkeypatch.setattr(directory.shell, "run", lambda *a, **k: Ran("{}"))
    monkeypatch.setattr(directory.shell, "run_json",
                        lambda *a, **k: {"cn": "hpc", "uniqueMember": ["uid=carol"]})

    shown = directory.Backend().get_group("hpc")
    assert shown["member"] == ["uid=carol"]
    assert "uniqueMember" not in shown


def test_the_directory_shape_the_ood_application_will_meet(rig, monkeypatch):
    """
    Pinned deliberately. Luna wraps a record in config and keys it by name; this
    answers the record, so repointing the app takes two unwraps out of it.
    """
    from trixd.plugins.directory import backend as directory

    monkeypatch.setattr(directory.shell, "run", lambda *a, **k: Ran("{}"))
    monkeypatch.setattr(directory.shell, "run_json",
                        lambda *a, **k: {"uid": "carol", "uidNumber": "1051"})

    shown = directory.Backend().get_user("carol")
    assert shown["uid"] == "carol"
    assert "config" not in shown, "no Luna envelope here"
    assert "carol" not in shown, "not keyed by name either"


def test_a_missing_directory_user_is_a_404(rig, monkeypatch):
    """
    obol naming the user as one that does not exist is a missing user, not an empty one.
    """
    from trixd.plugins.directory import backend as directory

    monkeypatch.setattr(directory.shell, "run", lambda *a, **k: Ran(
        "", 1, "[LookupError] User 'nobody' does not exist"))
    with pytest.raises(NotFound):
        directory.Backend().get_user("nobody")


def test_obol_is_never_given_a_shell_string(rig, monkeypatch):
    """
    Every call is an argument list, so a value with a space cannot become a command.
    """
    from trixd.plugins.directory import backend as directory

    seen = []
    monkeypatch.setattr(directory.shell, "run",
                        lambda argv, *a, **k: (seen.append(argv), Ran("{}"))[1])
    monkeypatch.setattr(directory.shell, "run_json",
                        lambda argv, *a, **k: (seen.append(argv), {})[1])
    directory.Backend().update_user("carol", {"surname": "carol; rm -rf /"})

    assert seen, "nothing ran"
    for argv in seen:
        assert isinstance(argv, list), argv
        assert argv[0] == "obol"
    assert "carol; rm -rf /" in seen[1], "the value is one argument, not parsed"


def test_a_service_outside_the_catalogue_is_refused(rig):
    """
    An endpoint that took any unit name would restart anything on the controller.
    """
    from trixd.plugins.services import backend as services

    with pytest.raises(NotFound):
        services.Backend().status("sshd")


def test_an_unknown_service_action_is_refused(rig):
    """
    The verb list is closed, so a typo cannot reach the command line.
    """
    from trixd.plugins.services import backend as services

    with pytest.raises(BadRequest):
        services.Backend().act("slurmctld", "obliterate")


def test_the_service_catalogue_round_trips(rig):
    """
    What is written is what comes back, through the declaration store.
    """
    from trixd.plugins.services import backend as services

    backend = services.Backend()
    backend.catalogue(body={"services": {"demo": "demo.service"}})
    assert backend.catalogue()["services"]["demo"] == "demo.service"


def test_a_systemctl_that_did_not_run_is_not_silent(rig, monkeypatch):
    """
    A whole-command failure reads as every service being unknown, and one unit systemd
    answered nothing about reads the same, so only the journal tells the two apart.
    """
    from trixd.plugins.services import backend as services

    monkeypatch.setattr(services.shell, "run",
                        lambda *a, **k: Ran("", 1, "Failed to get properties"))
    records = []
    handler = logging.Handler()
    handler.emit = records.append
    level = services.LOGGER.level
    services.LOGGER.addHandler(handler)
    services.LOGGER.setLevel(logging.DEBUG)
    try:
        listed = services.Backend().list_services()
    finally:
        services.LOGGER.removeHandler(handler)
        services.LOGGER.setLevel(level)

    assert listed["services"], "the catalogue answered nothing, so nothing was read"
    assert all(state["active"] == "unknown" for state in listed["services"].values()), \
        "the stand-in answered a state after all"
    said = [record.getMessage() for record in records if record.levelno >= logging.ERROR]
    assert said, "a systemctl that did not run left no trace at all"
    assert "Failed to get properties" in said[0], said


def test_the_genders_render_builds_from_the_node_list(rig, monkeypatch, tmp_path):
    """
    The whole node list reaches the file in one pass, every node by `all` and by its group,
    and a file without the managed block is reported as such rather than as a generic
    failure.
    """
    from trixd.common.errors import BackendFailure
    from trixd.plugins.genders import backend as genders

    nodes = [{"name": "node001", "group": "compute"}, {"name": "node002", "group": "compute"}]
    path = tmp_path / "genders"
    path.write_text("#### TrinityX Managed block start ####\n"
                    "#### TrinityX Managed block end   ####\n", encoding="utf-8")
    monkeypatch.setattr(genders, "node_set", lambda: nodes)
    monkeypatch.setitem(genders.WRITES, "genders_file", str(path))

    assert genders.Backend().render_genders() == {"nodes": 2, "file": str(path)}
    assert path.read_text(encoding="utf-8") == (
        "#### TrinityX Managed block start ####\n"
        "\nnode001 all,compute\nnode002 all,compute\n"
        "#### TrinityX Managed block end   ####\n"), path.read_text(encoding="utf-8")

    path.write_text("# the site's own genders file\n", encoding="utf-8")
    with pytest.raises(BackendFailure, match="has no TrinityX managed block"):
        genders.Backend().render_genders()


def test_the_prometheus_targets_render_is_service_discovery(rig, monkeypatch):
    """
    http_sd reads this, so it must be a list of target and label objects.
    """
    from trixd.plugins.prometheus import backend as prometheus

    class Luna:
        """
        Two nodes, as Luna would answer them.
        """

        def nodes(self):
            """
            Every node this stubbed Luna knows.
            """
            return {"node001": {"hostname": "node001.cluster", "group": "compute"},
                    "node002": {"hostname": "node002.cluster", "group": "compute"}}

        def node(self, name):
            """
            One node by name, or None.
            """
            return self.nodes().get(name)

        def networks(self):
            """
            No networks, which is enough for a target.
            """
            return {}

    monkeypatch.setattr(prometheus, "luna", lambda: Luna())
    document = prometheus.Backend().render_targets()

    assert isinstance(document, list)
    for entry in document:
        assert "targets" in entry and isinstance(entry["targets"], list)
        assert "labels" in entry and isinstance(entry["labels"], dict)


def test_the_scaffold_writes_a_plugin_that_loads(rig, tmp_path, client, headers):
    """
    The guide says start from something that works, so it has to actually work.
    """
    from trixd.common.settings import ApiSettings, current as settings
    from trixd.core.plugins import loader, scaffold

    written = scaffold.new("hello", settings().plugins.directory)
    assert any(path.endswith("manifest.yaml") for path in written)

    # The reload example goes to the default listener, and the contract is in the published docs.
    defaults = ApiSettings()
    readme = open(next(path for path in written if path.endswith("README")), encoding="utf-8").read()
    port = defaults.bind.rsplit(":", 1)[1]
    assert f"{defaults.protocol}://127.0.0.1:{port}/api/v1/system/plugins/hello/reload" in readme
    assert "https://docs.clustervision.com/admin/trixd-plugin-guide/" in readme

    entry = loader.load(rig, "hello")
    assert entry.state == "loaded"
    assert entry.routes, "it declared endpoints and served none"

    answer = client.get(f"{API_PREFIX}/hello", headers=headers)
    assert answer.status_code == 200, answer.text
    assert answer.json()["plugin"] == "hello"

    changed = client.patch(f"{API_PREFIX}/hello/setting",
                           json={"value": "set"}, headers=headers)
    assert changed.status_code == 200, changed.text
    assert client.get(f"{API_PREFIX}/hello/setting",
                      headers=headers).json()["value"] == "set"


def test_the_scaffold_refuses_a_reserved_or_bad_name(rig):
    """
    The daemon's own prefixes are reserved, a shipped plugin's name is taken, and a name
    that is not a path segment is not a name.
    """
    from trixd.common.errors import Conflict
    from trixd.common.settings import current as settings
    from trixd.core.plugins import scaffold

    for reserved in ("auth", "system", "identity", "docs"):
        with pytest.raises(BadRequest):
            scaffold.new(reserved, settings().plugins.directory)
    for shipped in ("luna", "prometheus"):
        with pytest.raises(Conflict, match="shipped plugin"):
            scaffold.new(shipped, str(settings().plugins.custom_directory),
                         settings().plugins.directory)
    with pytest.raises(BadRequest):
        scaffold.new("Not A Name", settings().plugins.directory)

    scaffold.new("once", settings().plugins.directory)
    with pytest.raises(Conflict):
        scaffold.new("once", settings().plugins.directory)


def test_the_hardware_rules_take_lunas_shape(rig, tmp_path, monkeypatch):
    """
    The metric the exporter emits, the labels Luna selects on, and Luna's alert and group.
    """
    from types import SimpleNamespace
    from trixd.plugins.prometheus import backend as prometheus

    class Luna:
        """
        One node, as Luna would answer it.
        """

        def node(self, name):
            """
            The record the targets render reads the hostname from.
            """
            return {"hostname": "node001.cluster", "group": "compute"}

    asked = {}

    def query(url, params=None, **_):
        """
        Prometheus, answering two components, one of them InfiniBand.
        """
        asked["query"] = params["query"]
        result = [{"metric": {"hostname": "node001.cluster", "luna_group": "compute",
                              "class": "memory", "description": "DIMM", "product": "P",
                              "vendor": "V", "serial": "S1"}},
                  {"metric": {"hostname": "node001.cluster", "luna_group": "compute",
                              "class": "network", "description": "interface", "product": "IB",
                              "vendor": "M", "serial": "S2"}}]
        return SimpleNamespace(status_code=200, json=lambda: {"data": {"result": result}})

    monkeypatch.setattr(prometheus, "luna", lambda: Luna())
    monkeypatch.setattr(prometheus.requests, "get", query)
    monkeypatch.setattr(prometheus.shell, "run",
                        lambda *args, **kwargs: SimpleNamespace(ok=True, out="", err=""))
    backend = prometheus.Backend()
    backend.config(body={"rules_directory": str(tmp_path)})

    answer = backend.import_hw_rules("node001", {"force": True})
    assert answer == {"hostname": "node001.cluster", "rules": 2, "changed": True}
    assert 'hostname="node001.cluster"' in asked["query"]
    assert "by (hostname,luna_group,class,description,product,vendor,serial)" in asked["query"]

    group = backend.get_hw_rules("node001")["groups"][0]
    assert group["name"] == "trinityx_hw"
    memory, infiniband = group["rules"]
    assert memory["alert"] == "MissingHardwareComponent"
    assert memory.get("for") == prometheus.DEFAULT_CONFIG["hw_alert_grace"]
    assert memory["expr"] == ('absent(lshw_device{hostname="node001.cluster",luna_group="compute",'
                              'class="memory",description="DIMM",product="P",vendor="V",'
                              'serial="S1"})')
    assert "serial=" not in infiniband["expr"]
    assert (tmp_path / "trix.hw.node001.cluster.rules").is_file()


def test_a_generated_hardware_alert_waits_before_it_fires(rig, monkeypatch):
    """
    A generated hardware alert carries a grace period, and its length is the configured one
    rather than a constant.

    absent() is true while a node's rule file is stale, which it briefly is after the node
    changes group, and the drainer acts on the nhc label as soon as an alert fires - so an
    alert with nothing to wait out drains a node that was never away.
    """
    from trixd.plugins.prometheus.backend import COMPONENT_LABELS, DEFAULT_CONFIG, Backend

    backend = Backend()
    monkeypatch.setattr(backend, "_components",
                        lambda host: [{label: "x" for label in COMPONENT_LABELS}])
    monkeypatch.setattr(backend, "settings", lambda: {})

    shipped = backend._generate_hw_rules("node001")["groups"][0]["rules"][0]
    assert shipped.get("for"), \
        "a generated hardware alert has no for clause, so it fires on the first evaluation"

    backend.config(body={"hw_alert_grace": "11m"})
    configured = backend._generate_hw_rules("node001")["groups"][0]["rules"][0]
    assert configured.get("for") == "11m", \
        f"the grace period is not read from the configuration: {configured.get('for')!r}"
    assert shipped["for"] == DEFAULT_CONFIG["hw_alert_grace"]


def test_rules_sent_in_keep_the_grace_period_they_were_sent_with(rig, tmp_path, monkeypatch):
    """
    The grace period on a generated hardware rule is this plugin's; the one on a rule written
    in the alertx wizard is the user's, and it survives being stored and written.

    The two paths share only the writer, which takes the document as it is given. A default
    applied there instead would replace a length the user chose, and nothing would say so.
    """
    import yaml

    backend = _prometheus_rig(tmp_path, monkeypatch, {})
    sent = {"groups": [
        {"name": "trinityx_generic",
         "rules": [{"alert": "NodeDown", "expr": 'up{exporter="node"} == 0', "for": "90s",
                    "labels": {"severity": "critical"},
                    "annotations": {"description": "it has not answered"}}]},
        {"name": "service_slurm",
         "rules": [{"alert": "SlurmDown", "expr": 'up{exporter="slurm"} == 0',
                    "labels": {"severity": "warning"}}]}]}

    backend.rules(body=sent)

    assert backend.rules()["groups"][0]["rules"][0].get("for") == "90s"
    written = yaml.safe_load((tmp_path / "trix.generic.rules").read_text(encoding="utf-8"))
    assert written["groups"][0]["rules"][0].get("for") == "90s", written
    # And one sent without a grace period is left without one, rather than taking a default
    # meant for the rules this plugin generates itself.
    service = yaml.safe_load((tmp_path / "trix.service.rules").read_text(encoding="utf-8"))
    assert "for" not in service["groups"][0]["rules"][0], service


def _hw_file(directory, host, group, parts=("memory", "disk")):
    """
    A hardware rule file in Luna's shape, one rule per part.
    """
    import yaml

    rules = [{"alert": "MissingHardwareComponent",
              "expr": f'absent(lshw_device{{hostname="{host}",luna_group="{group}",class="{part}",'
                      f'description="{part} of {host}",serial="S-{part}"}})',
              "labels": {"severity": "warning", "category": "hardware", "nhc": True,
                         "disabled": False},
              "annotations": {"description": "Hardware component {{ $labels.class }} is missing."}}
             for part in parts]
    path = directory / f"trix.hw.{host}.rules"
    path.write_text(yaml.safe_dump({"groups": [{"name": "trinityx_hw", "rules": rules}]}),
                    encoding="utf-8")
    return path


def _prometheus_rig(tmp_path, monkeypatch, nodes):
    """
    A prometheus backend writing to tmp_path, with Luna answering these nodes and no systemctl.
    """
    from types import SimpleNamespace
    from trixd.plugins.prometheus import backend as prometheus

    class Luna:
        """
        Luna, answering the nodes the test gave it.
        """

        def nodes(self):
            """
            Every node.
            """
            return nodes

        def node(self, name):
            """
            One node, or None.
            """
            return nodes.get(name)

    monkeypatch.setattr(prometheus, "luna", lambda: Luna())
    monkeypatch.setattr(prometheus.shell, "run",
                        lambda *args, **kwargs: SimpleNamespace(ok=True, out="", err=""))
    backend = prometheus.Backend()
    backend.config(body={"rules_directory": str(tmp_path)})
    return backend


# Which of Luna's tables each field of the config/node document is assembled from. The
# document is Luna's, so a producer reading a field depends on every table beneath it -
# `hostname` is the node's name and the name of the network its provisioning interface
# has an address on, which is four tables for one string.
NODE_DOCUMENT: dict = {
    "hostname": ("node", "nodeinterface", "ipaddress", "network"),
    "group": ("group",),
    "provision_interface": ("node", "group"),
    "interfaces": ("nodeinterface", "ipaddress"),
    "interface": ("nodeinterface",),
    "ipaddress": ("ipaddress",),
    "ipaddress_ipv6": ("ipaddress",),
    "macaddress": ("nodeinterface",),
    "network": ("network",),
}


def _watch(value, seen: set):
    """
    The same value, with every record inside it watching what is read of it.
    """
    if isinstance(value, dict):
        return _Watched(value, seen)
    if isinstance(value, list):
        return [_watch(one, seen) for one in value]
    return value


class _Watched(dict):
    """
    A record as Luna answered it, remembering which of its fields a producer read.
    """

    def __init__(self, record: dict, seen: set) -> None:
        """
        Hold the record, and the set every read of it is noted in.
        """
        super().__init__({key: _watch(value, seen) for key, value in record.items()})
        self.seen = seen

    def __getitem__(self, key):
        """
        One field, noted.
        """
        self.seen.add(key)
        return super().__getitem__(key)

    def get(self, key, default=None):
        """
        One field or a default, noted: a field read and found empty is still read.
        """
        self.seen.add(key)
        return super().get(key, default)

    def __contains__(self, key) -> bool:
        """
        Whether a field is here, noted: absence is read as much as presence is.
        """
        self.seen.add(key)
        return super().__contains__(key)

    def keys(self):
        """
        Every field, so a producer that takes the whole record depends on all of them.
        """
        self.seen.update(super().keys())
        return super().keys()

    def items(self):
        """
        As keys: the whole record was read.
        """
        self.seen.update(super().keys())
        return super().items()

    def values(self):
        """
        As keys: the whole record was read.
        """
        self.seen.update(super().keys())
        return super().values()


def _declares_every_table_beneath(key: str, declared: dict, seen: set) -> None:
    """
    Every Luna table under a field this producer read is one the render declares.
    """
    assert key in declared, f"no shipped manifest declares a render at {key}"
    assert seen, f"{key} read no field of Luna's node document, so this proves nothing"
    for field in sorted(seen):
        assert field in NODE_DOCUMENT, \
            (f"{key} reads {field} of Luna's node document and this test cannot say which "
             f"of Luna's tables carry it; add it to NODE_DOCUMENT and declare those tables")
        for table in NODE_DOCUMENT[field]:
            assert f"luna.{table}" in declared[key], \
                (f"{key} reads {field}, which Luna builds from {table}, and does not declare "
                 f"luna.{table} - so nothing wakes it when that table alone moves")


class _LunaWasRead(Exception):
    """
    What a stand-in node_set raises once Luna has been read, so a render stops before it writes.
    """


def test_every_render_declares_the_luna_tables_its_producer_reads(rig, tmp_path, monkeypatch):
    """
    What a render declares is kept by hand beside what its producer reads, and the two had
    already drifted twice: both prometheus renders label by the group name without declaring
    the group table, and the address the targets document publishes comes out of two tables
    no render named - so a group rename and a re-address left the published documents stale
    with nothing to say so.

    Driven from the shipped manifests, against a Luna whose records note what was read of
    them, so a field read without its tables declared fails here. Every render declaring a
    Luna table is run through the handler its manifest names, so the next one to declare
    one arrives here by itself. What it cannot see is a field read from anything but the
    node document, and a table whose contribution to a field changes at Luna; NODE_DOCUMENT
    is where that is written down.
    """
    import glob as globbing

    import yaml

    from trixd.plugins.genders import backend as genders
    from trixd.plugins.slurm import backend as slurm

    here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    declared, reading = {}, {}
    for found in sorted(globbing.glob(os.path.join(here, "trixd/plugins/*/manifest.yaml"))):
        with open(found, encoding="utf-8") as handle:
            document = yaml.safe_load(handle)
        for endpoint in document.get("endpoints") or []:
            if endpoint.get("render"):
                key = f"{document['plugin']}/{endpoint['path']}"
                declared[key] = set(endpoint["render"].get("inputs") or [])
                if any(one.startswith("luna.") for one in declared[key]):
                    reading[key] = (document["plugin"], endpoint["handler"])
    assert len(declared) >= 4, f"the manifests declared no renders to check: {declared}"
    assert len(reading) >= 4, f"hardly a render declares a Luna table: {sorted(reading)}"

    record = {"hostname": "node001.cluster", "group": "compute",
              "provision_interface": "BOOTIF",
              "interfaces": [{"interface": "BOOTIF", "ipaddress": "10.141.0.1",
                              "network": "cluster", "macaddress": "aa:bb:cc:dd:ee:01"}]}

    held = {}
    backend = _prometheus_rig(tmp_path, monkeypatch, held)
    _hw_file(tmp_path, "node001.cluster", "compute")

    def through_prometheus(handler: str, seen: set) -> None:
        """
        The whole render, against the one watched node.
        """
        held.clear()
        held["node001"] = _Watched(record, seen)
        getattr(backend, handler)()

    # The genders render reads the slurm plugin's node_set by its canonical path, so one
    # reader covers both; a genders plugin that grows its own reader fails here first.
    assert genders.node_set is slurm.node_set, \
        "genders no longer reads the slurm plugin's node_set, so it needs its own run here"
    node_set = slurm.node_set
    # Nowhere a save could hold a lock, so the slurm render goes straight to its read.
    slurm.Backend().config({"nodes_file": str(tmp_path / "slurm" / "slurm-nodes.conf")})

    def through_node_set(module):
        """
        The render as far as node_set, which is all it reads of Luna; what follows writes
        the files from the plain pairs node_set answered.
        """
        def read_and_stop():
            node_set()
            raise _LunaWasRead()

        def produce(handler: str, seen: set) -> None:
            with monkeypatch.context() as patch:
                patch.setattr(slurm, "luna", lambda: SimpleNamespace(
                    nodes=lambda: {"node001": _Watched(record, seen)}))
                patch.setattr(module, "node_set", read_and_stop)
                with pytest.raises(_LunaWasRead):
                    getattr(module.Backend(), handler)()
        return produce

    producers = {"prometheus": through_prometheus, "slurm": through_node_set(slurm),
                 "genders": through_node_set(genders)}
    exercised = set()
    for key, (plugin, handler) in sorted(reading.items()):
        if plugin in producers:
            seen = set()
            producers[plugin](handler, seen)
            _declares_every_table_beneath(key, declared, seen)
            exercised.add(key)
    assert exercised == set(reading), \
        (f"{sorted(set(reading) - exercised)} declare a Luna table and nothing here runs "
         f"them, so what they read of Luna goes unchecked: give the plugin a producer")


def test_a_renamed_node_keeps_its_hardware_rules(rig, tmp_path, monkeypatch):
    """
    The file follows the name and every selector names the new host; a near-namesake is untouched.
    """
    import yaml

    backend = _prometheus_rig(tmp_path, monkeypatch,
                              {"node002": {"hostname": "node002.cluster", "group": "compute"},
                               "node0010": {"hostname": "node0010.cluster", "group": "compute"}})
    _hw_file(tmp_path, "node001.cluster", "compute")
    decoy = _hw_file(tmp_path, "node0010.cluster", "compute")
    before = decoy.read_text(encoding="utf-8")

    outcome = backend.repair_hw_rules("node002", was="node001")

    assert outcome["moved"] == ["trix.hw.node001.cluster.rules"]
    assert not (tmp_path / "trix.hw.node001.cluster.rules").exists()
    moved = (tmp_path / "trix.hw.node002.cluster.rules").read_text(encoding="utf-8")
    document = yaml.safe_load(moved)
    for rule in document["groups"][0]["rules"]:
        assert 'hostname="node002.cluster"' in rule["expr"]
        assert 'hostname="node001.cluster"' not in rule["expr"]
        assert "of node001.cluster" in rule["expr"], "a part label is not a node label"
    assert decoy.read_text(encoding="utf-8") == before


def test_a_rename_luna_already_did_is_finished(rig, tmp_path, monkeypatch):
    """
    Luna's hook renames the file and nothing inside it; the content is repaired in place.
    """
    backend = _prometheus_rig(tmp_path, monkeypatch,
                              {"node002": {"hostname": "node002.cluster", "group": "compute"}})
    stale = _hw_file(tmp_path, "node001.cluster", "compute")
    stale.rename(tmp_path / "trix.hw.node002.cluster.rules")

    outcome = backend.repair_hw_rules("node002", was="node001")

    assert outcome["moved"] == [] and outcome["rewritten"] == ["trix.hw.node002.cluster.rules"]
    text = (tmp_path / "trix.hw.node002.cluster.rules").read_text(encoding="utf-8")
    assert 'hostname="node002.cluster"' in text and 'hostname="node001.cluster"' not in text


def test_a_rename_straight_back_keeps_the_rules_a_reconcile_retired_in_between(
        rig, tmp_path, monkeypatch):
    """
    Luna holds the name a node went back to before that rename's hook is queued, so a
    reconcile between the two hooks retires the file the second one has to move back.
    """
    held = {"node006": {"hostname": "node006.cluster", "group": "compute"}}
    backend = _prometheus_rig(tmp_path, monkeypatch, held)
    _hw_file(tmp_path, "node005.cluster", "compute")

    backend.node_updated(name="node005", newnodename="node006")
    assert (tmp_path / "trix.hw.node006.cluster.rules").exists()
    held.clear()
    held["node005"] = {"hostname": "node005.cluster", "group": "compute"}
    assert backend.render_rule_files()["retired"] == ["trix.hw.node006.cluster.rules"]

    backend.node_updated(name="node006", newnodename="node005")

    live = tmp_path / "trix.hw.node005.cluster.rules"
    assert live.exists(), f"node005 was left with no rule file: {sorted(os.listdir(tmp_path))}"
    text = live.read_text(encoding="utf-8")
    assert 'hostname="node005.cluster"' in text and 'hostname="node006' not in text


def test_a_rename_straight_back_keeps_the_rules_a_reconcile_retired_before_either_hook(
        rig, tmp_path, monkeypatch):
    """
    A reconcile between Luna's first rename and its hook retires the file under the name
    the node goes back to; the first hook then finds the node gone, and only the second
    can return the file.
    """
    held = {"node006": {"hostname": "node006.cluster", "group": "compute"}}
    backend = _prometheus_rig(tmp_path, monkeypatch, held)
    _hw_file(tmp_path, "node005.cluster", "compute")
    assert backend.render_rule_files()["retired"] == ["trix.hw.node005.cluster.rules"]
    held.clear()
    held["node005"] = {"hostname": "node005.cluster", "group": "compute"}

    backend.node_updated(name="node005", newnodename="node006")
    backend.node_updated(name="node006", newnodename="node005")

    live = tmp_path / "trix.hw.node005.cluster.rules"
    assert live.exists(), f"node005 was left with no rule file: {sorted(os.listdir(tmp_path))}"
    assert 'hostname="node005.cluster"' in live.read_text(encoding="utf-8")


def test_a_hook_for_a_node_luna_no_longer_holds_says_it_skipped(rig, tmp_path, monkeypatch):
    """
    A rename undone before its hook runs leaves that hook nothing to do, and the journal
    is the only place that can say so.
    """
    from trixd.plugins.prometheus import backend as prometheus

    held = {"node005": {"hostname": "node005.cluster", "group": "compute"}}
    backend = _prometheus_rig(tmp_path, monkeypatch, held)
    records = []
    handler = logging.Handler()
    handler.emit = records.append
    level = prometheus.LOGGER.level
    prometheus.LOGGER.addHandler(handler)
    prometheus.LOGGER.setLevel(logging.DEBUG)
    try:
        backend.node_updated(name="node005", newnodename="node006")
    finally:
        prometheus.LOGGER.removeHandler(handler)
        prometheus.LOGGER.setLevel(level)

    said = [record.getMessage() for record in records if "skipped" in record.getMessage()]
    assert said, "a hook Luna had already overtaken left no trace at all"
    assert "node006" in said[0] and "node005" in said[0], said


@pytest.mark.parametrize("was, now", [("node009", "node005"), ("node005", "node006")],
                         ids=["renamed onto its name", "renamed from its name"])
def test_a_deleted_node_leaves_nothing_for_a_rename_to_restore(rig, tmp_path, monkeypatch,
                                                                was, now):
    """
    A file the reconcile retired for a node Luna then deletes is never handed to another
    node that is later renamed to, or from, the same name.
    """
    held = {"node001": {"hostname": "node001.cluster", "group": "compute"}}
    backend = _prometheus_rig(tmp_path, monkeypatch, held)
    _hw_file(tmp_path, "node005.cluster", "compute")
    assert backend.render_rule_files()["retired"] == ["trix.hw.node005.cluster.rules"]

    backend.node_deleted(name="node005")
    held[now] = {"hostname": f"{now}.cluster", "group": "compute"}
    backend.node_updated(name=was, newnodename=now)

    assert sorted(p.name for p in tmp_path.glob("trix.hw.*.rules")) == [], \
        f"a deleted node's rules were restored onto the node now called {now}"


def _rename_and_back():
    """
    Every order of Luna's two renames, their two hooks and up to two reconciles: a hook
    runs after its own rename, the second hook after the first.
    """
    import itertools

    for base in (("L1", "L2", "H1", "H2"), ("L1", "H1", "L2", "H2")):
        for count in (0, 1, 2):
            for slots in itertools.combinations_with_replacement(range(5), count):
                steps = list(base)
                for offset, slot in enumerate(sorted(slots)):
                    steps.insert(slot + offset, "R")
                yield tuple(steps)


@pytest.mark.parametrize("steps", sorted(set(_rename_and_back())), ids=" ".join)
def test_a_rename_straight_back_keeps_the_rules_in_every_order(rig, tmp_path, monkeypatch,
                                                               steps):
    """
    However the hooks and reconciles of a rename and its undo interleave, the node ends with
    its own file and nothing is left remembered for a later rename to take.
    """
    held = {"node005": {"hostname": "node005.cluster", "group": "compute"}}
    backend = _prometheus_rig(tmp_path, monkeypatch, held)
    _hw_file(tmp_path, "node005.cluster", "compute")
    for step in steps:
        if step in ("L1", "L2"):
            name = "node006" if step == "L1" else "node005"
            held.clear()
            held[name] = {"hostname": f"{name}.cluster", "group": "compute"}
        elif step == "R":
            backend.render_rule_files()
        elif step == "H1":
            backend.node_updated(name="node005", newnodename="node006")
        else:
            backend.node_updated(name="node006", newnodename="node005")

    live = sorted(p.name for p in tmp_path.glob("trix.hw.*.rules"))
    assert live == ["trix.hw.node005.cluster.rules"], f"left with {live}"
    text = (tmp_path / live[0]).read_text(encoding="utf-8")
    assert 'hostname="node005.cluster"' in text and "node006" not in text
    assert backend.reconciled_away == set()


def test_a_group_change_rewrites_the_selector(rig, tmp_path, monkeypatch):
    """
    luna_group sits in the same selector, so a node moved between groups breaks the same way.
    """
    backend = _prometheus_rig(tmp_path, monkeypatch,
                              {"node001": {"hostname": "node001.cluster", "group": "gpu"}})
    _hw_file(tmp_path, "node001.cluster", "compute")

    outcome = backend.repair_hw_rules("node001")

    assert outcome["rewritten"] == ["trix.hw.node001.cluster.rules"]
    text = (tmp_path / "trix.hw.node001.cluster.rules").read_text(encoding="utf-8")
    assert 'luna_group="gpu"' in text and 'luna_group="compute"' not in text


def test_a_node_update_carrying_fields_the_handler_does_not_use_still_repairs(
        rig, tmp_path, monkeypatch):
    """
    What a Luna hook sends is its business, and a field this handler has no use for must
    not stop it: the payload of an interface write names the interface, its address and
    its network, and none of those are parameters here.

    The dispatcher wakes the renders outside the guard that catches a handler raising, so
    a refused key wakes every render and leaves the rule files untouched - the one failure
    shape that reads as success from both ends.
    """
    backend = _prometheus_rig(tmp_path, monkeypatch,
                              {"node001": {"hostname": "node001.cluster", "group": "gpu"}})
    rules = _hw_file(tmp_path, "node001.cluster", "compute")

    refused = ""
    try:
        backend.node_updated(name="node001", interface="BOOTIF", ipaddress="10.141.0.9",
                             ipaddress_ipv6=None, network="cluster", networktype="ethernet",
                             zone="cluster")
    except TypeError as error:
        refused = str(error)

    assert not refused, f"the handler refused what a hook sent it: {refused}"
    text = rules.read_text(encoding="utf-8")
    assert 'luna_group="gpu"' in text and 'luna_group="compute"' not in text, (
        f"the payload was taken and the rules were left as they were: {text}")


def test_a_node_update_carrying_only_the_name_still_repairs(rig, tmp_path, monkeypatch):
    """
    A short payload is as legitimate as a long one: an interface removal can name the node
    and the interface and have nothing else cheaply to hand.
    """
    backend = _prometheus_rig(tmp_path, monkeypatch,
                              {"node001": {"hostname": "node001.cluster", "group": "gpu"}})
    rules = _hw_file(tmp_path, "node001.cluster", "compute")

    refused = ""
    try:
        backend.node_updated(name="node001", interface="BOOTIF")
    except TypeError as error:
        refused = str(error)

    assert not refused, f"the handler refused what a hook sent it: {refused}"
    text = rules.read_text(encoding="utf-8")
    assert 'luna_group="gpu"' in text and 'luna_group="compute"' not in text, (
        f"the payload was taken and the rules were left as they were: {text}")


def test_a_node_delete_carrying_fields_the_handler_does_not_use_still_retires(
        rig, tmp_path, monkeypatch):
    """
    The same for the delete handler, which a node hook reaches with its own payload.
    """
    backend = _prometheus_rig(tmp_path, monkeypatch, {})
    _hw_file(tmp_path, "node001.cluster", "compute")

    refused = ""
    try:
        backend.node_deleted(name="node001.cluster", group="compute")
    except TypeError as error:
        refused = str(error)

    assert not refused, f"the handler refused what a hook sent it: {refused}"
    assert not (tmp_path / "trix.hw.node001.cluster.rules").exists(), \
        "the payload was taken and the rule file was left loading"


def test_relabel_touches_only_equality_matchers_on_node_labels():
    """
    A regex matcher, a negation and any other label keep their text to the character.
    """
    from trixd.plugins.prometheus.backend import _relabel

    expr = ('absent(lshw_device{hostname="node001.cluster",hostname!~"node001.*",'
            'luna_group="a",description="hostname=\\"node001.cluster\\""})')
    fixed = _relabel(expr, {"hostname": "node002.cluster", "luna_group": "b"})
    assert fixed == ('absent(lshw_device{hostname="node002.cluster",hostname!~"node001.*",'
                     'luna_group="b",description="hostname=\\"node001.cluster\\""})')


def test_a_deleted_node_has_its_rules_retired(rig, tmp_path, monkeypatch):
    """
    Out of the glob Prometheus loads, kept under backup/ with a timestamp.
    """
    backend = _prometheus_rig(tmp_path, monkeypatch, {})
    _hw_file(tmp_path, "node009.cluster", "compute")

    outcome = backend.remove_hw_rules("node009")

    assert outcome["retired"] == ["trix.hw.node009.cluster.rules"]
    assert not (tmp_path / "trix.hw.node009.cluster.rules").exists()
    assert list((tmp_path / "backup").glob("trix.hw.node009.cluster.rules.*"))


def test_the_rule_file_render_reconciles_against_luna(rig, tmp_path, monkeypatch):
    """
    Drift is rewritten, a file for a node Luna no longer has is retired, a correct one is untouched.
    """
    backend = _prometheus_rig(tmp_path, monkeypatch,
                              {"node001": {"hostname": "node001.cluster", "group": "gpu"},
                               "node002": {"hostname": "node002.cluster", "group": "compute"}})
    _hw_file(tmp_path, "node001.cluster", "compute")
    right = _hw_file(tmp_path, "node002.cluster", "compute")
    before = right.read_text(encoding="utf-8")
    _hw_file(tmp_path, "node009.cluster", "compute")

    outcome = backend.render_rule_files()

    assert outcome["repaired"] == ["trix.hw.node001.cluster.rules"]
    assert outcome["retired"] == ["trix.hw.node009.cluster.rules"]
    repaired = (tmp_path / "trix.hw.node001.cluster.rules").read_text(encoding="utf-8")
    assert 'luna_group="gpu"' in repaired
    assert right.read_text(encoding="utf-8") == before
    assert not (tmp_path / "trix.hw.node009.cluster.rules").exists()


def test_the_reconcile_removes_nothing_when_luna_lists_no_nodes(rig, tmp_path, monkeypatch):
    """
    An empty answer is not a cluster with no nodes; the files stay exactly as they are.
    """
    backend = _prometheus_rig(tmp_path, monkeypatch, {})
    kept = _hw_file(tmp_path, "node001.cluster", "compute")
    before = kept.read_text(encoding="utf-8")

    outcome = backend.render_rule_files()

    assert outcome["repaired"] == [] and outcome["retired"] == []
    assert kept.read_text(encoding="utf-8") == before


def test_the_targets_render_keeps_what_it_served_when_luna_lists_no_nodes(
        rig, tmp_path, monkeypatch):
    """
    The same rule the reconcile above follows, for the document Prometheus discovers from:
    an empty answer is not a cluster with no nodes, and a document without them stops every
    node metric at once. The render refuses, and what was already served stays.
    """
    from trixd.core.plugins.manifest import Render
    from trixd.core.render.engine import current as renders

    nodes = {"node001": {"hostname": "node001.cluster", "group": "compute"}}
    backend = _prometheus_rig(tmp_path, monkeypatch, nodes)
    item = renders().register("prometheus", "renders/targets",
                              Render(inputs=["luna.node"], coalesce="1s"),
                              backend.render_targets)
    try:
        assert renders().run(item) is True, "the first render produced nothing"
        served = item.document
        assert [entry for entry in served if "node001.cluster" in entry["targets"][0]], \
            "node001 was never in the document, so emptying it would prove nothing"

        nodes.clear()

        assert renders().run(item) is False, "a document with no nodes in it was produced"
        assert item.document == served, "the targets already served were replaced"
    finally:
        renders().forget("prometheus")


def test_forgetting_an_exporter_name_too_long_for_the_column_is_refused(rig, tmp_path,
                                                                        monkeypatch):
    """
    The write path refuses it; answering 200 to the same name only because this is the
    delete would say the request was understood.
    """
    from trixd.common.errors import BadRequest

    backend = _prometheus_rig(tmp_path, monkeypatch, {})
    with pytest.raises(BadRequest):
        backend.remove_exporter("e" * 256)
    with pytest.raises(BadRequest):
        backend.remove_applied("")


def test_two_repairs_may_meet_on_one_file(rig, tmp_path, monkeypatch):
    """
    The worker and a render can reach the same file; the one that finds it gone carries on.
    """
    from trixd.plugins.prometheus.backend import _discard

    backend = _prometheus_rig(tmp_path, monkeypatch, {})
    _discard(str(tmp_path / "never-there.rules"))
    assert backend._retire(str(tmp_path / "never-there.rules")) == ""
    assert backend.remove_hw_rules("node001") == {"node": "node001", "retired": []}


def test_an_emptied_rule_group_empties_its_file(rig, tmp_path, monkeypatch):
    """
    Taking every service group out leaves the service file empty, not as it was.
    """
    from trixd.plugins.prometheus import backend as prometheus

    backend = _prometheus_rig(tmp_path, monkeypatch, {})
    service = os.path.join(str(tmp_path), prometheus.SERVICE_RULES)
    backend.rules(body={"groups": [{"name": "service-a", "rules": []},
                                   {"name": "generic", "rules": []}]})
    assert "service-a" in open(service, encoding="utf-8").read()
    backend.rules(body={"groups": [{"name": "generic", "rules": []}]})
    assert "service-a" not in open(service, encoding="utf-8").read()


RULE_FILES: str = os.path.join(os.path.dirname(__file__), "rule_files")


def _rules_in(source) -> list:
    """
    Every rule of a rules document, or of the file at a path, in order.
    """
    import yaml

    if not isinstance(source, dict):
        source = yaml.safe_load(open(str(source), encoding="utf-8").read()) or {}
    return [rule for group in source.get("groups") or [] for rule in group.get("rules") or []]


def _nothing_stored_and_no_file_touched(directory, before: dict) -> None:
    """
    No rules declaration is held, and the rules directory is byte for byte as it was.
    """
    from trixd.utils import declarations

    assert declarations.read("prometheus", "rules", "", None) is None, "a GET stored the rules"
    assert _held_files(directory) == before, "a GET changed the rules directory"


def _held_files(directory) -> dict:
    """
    The rule files of a directory by name, as bytes, and the copies kept under backup/.
    The rig keeps its database in the same directory, so only these are compared.
    """
    held = {name: (directory / name).read_bytes() for name in sorted(os.listdir(directory))
            if name.endswith(".rules")}
    if os.path.isdir(directory / "backup"):
        held["backup/"] = sorted(os.listdir(directory / "backup"))
    return held


def test_the_rules_answer_what_the_installer_wrote_until_something_is_stored(rig, tmp_path,
                                                                           monkeypatch):
    """
    With nothing stored, the document is what the installer's two files hold, the service
    file's group renamed so it is written there again; sent back, both files hold the rules
    they held, and from then on what is stored answers.
    """
    import shutil

    backend = _prometheus_rig(tmp_path, monkeypatch, {})
    generic, service = tmp_path / "trix.generic.rules", tmp_path / "trix.service.rules"
    shutil.copy(os.path.join(RULE_FILES, "installer.generic.rules"), generic)
    shutil.copy(os.path.join(RULE_FILES, "installer.service.rules"), service)
    were = _rules_in(generic), _rules_in(service)
    assert len(were[0]) == 32 and len(were[1]) == 7, "the fixtures are not the installer's"
    before = _held_files(tmp_path)

    answer = backend.rules()

    assert [group["name"] for group in answer["groups"]] == ["trinityx", "service_trinityx"]
    assert _rules_in(answer) == were[0] + were[1]
    _nothing_stored_and_no_file_touched(tmp_path, before)
    # A render with nothing stored still leaves both files as they are.
    assert backend.render_rule_files()["written"] == []
    _nothing_stored_and_no_file_touched(tmp_path, before)

    assert backend.rules(body=answer) == answer
    assert (_rules_in(generic), _rules_in(service)) == were
    # The generic file already said the same, so it is not even rewritten.
    assert generic.read_bytes() == before["trix.generic.rules"]
    # Stored wins: the file changing underneath no longer changes the answer.
    service.write_text("groups: []\n", encoding="utf-8")
    assert backend.rules() == answer


def test_the_rules_answer_what_luna_wrote_with_every_kind_of_rule(rig, tmp_path, monkeypatch):
    """
    Luna writes one group called trinityx to each file, between document markers. A record
    rule and a rule of the hardware category in there come through and go back unchanged.
    """
    import yaml

    backend = _prometheus_rig(tmp_path, monkeypatch, {})
    held = {
        "trix.generic.rules": [
            {"alert": "ExporterDown", "expr": "up == 0", "for": "5m",
             "labels": {"severity": "info", "category": "generic", "nhc": False},
             "annotations": {"description": "Exporter {{$labels.exporter}} down"}},
            {"record": "node:load:avg5m", "expr": "avg by (hostname) (node_load5)"},
            {"alert": "DiskGone", "expr": 'absent(lshw_device{class="disk"})',
             "labels": {"severity": "warning", "category": "hardware", "disabled": True}}],
        "trix.service.rules": [
            {"alert": "SlurmDown", "expr": 'up{exporter="slurm"} == 0',
             "labels": {"severity": "critical", "category": "service"}}]}
    for name, rules in held.items():
        with open(tmp_path / name, "w", encoding="utf-8") as handle:
            yaml.safe_dump({"groups": [{"name": "trinityx", "rules": rules}]}, handle,
                           explicit_start=True, explicit_end=True)
    before = _held_files(tmp_path)

    answer = backend.rules()

    assert answer == {"groups": [
        {"name": "trinityx", "rules": held["trix.generic.rules"]},
        {"name": "service_trinityx", "rules": held["trix.service.rules"]}]}
    _nothing_stored_and_no_file_touched(tmp_path, before)
    backend.rules(body=answer)
    for name, rules in held.items():
        assert _rules_in(tmp_path / name) == rules, name


def test_several_groups_in_the_rule_files_keep_their_file_and_no_name_repeats(rig, tmp_path,
                                                                             monkeypatch):
    """
    Every group stays a group. One of the service file already named for it keeps its name,
    the others take the prefix, and a name that is taken is lengthened rather than repeated.
    """
    import yaml

    backend = _prometheus_rig(tmp_path, monkeypatch, {})

    def group(name: str) -> dict:
        """
        A group holding one rule that carries the file and the name it came from.
        """
        return {"name": name[1:], "rules": [{"alert": f"From{name}", "expr": "up == 0"}]}

    generic = [group("gsite"), group("gtrinityx")]
    service = [group("strinityx"), group("sservice_trinityx"), group("sservices-extra"),
               group("sother")]
    (tmp_path / "trix.generic.rules").write_text(yaml.safe_dump({"groups": generic}), "utf-8")
    (tmp_path / "trix.service.rules").write_text(yaml.safe_dump({"groups": service}), "utf-8")

    answer = backend.rules()

    assert [(one["name"], one["rules"][0]["alert"]) for one in answer["groups"]] == [
        ("site", "Fromgsite"), ("trinityx", "Fromgtrinityx"),
        ("service_trinityx_", "Fromstrinityx"), ("service_trinityx", "Fromsservice_trinityx"),
        ("services-extra", "Fromsservices-extra"), ("service_other", "Fromsother")]
    assert backend.rules() == answer, "the names differ from one reading to the next"
    backend.rules(body=answer)
    for name, groups in (("trix.generic.rules", generic), ("trix.service.rules", service)):
        written = yaml.safe_load((tmp_path / name).read_text(encoding="utf-8"))["groups"]
        assert [one["rules"] for one in written] == [one["rules"] for one in groups], name


def test_a_rule_file_that_is_absent_counts_as_empty(rig, tmp_path, monkeypatch):
    """
    Neither file gives the empty document, one file gives its own groups, and reading
    creates neither.
    """
    backend = _prometheus_rig(tmp_path, monkeypatch, {})
    assert backend.rules() == {"groups": []}
    assert _held_files(tmp_path) == {}

    (tmp_path / "trix.service.rules").write_text(
        "groups:\n- name: trinityx\n  rules:\n  - alert: A\n    expr: up == 0\n", "utf-8")
    assert backend.rules() == {"groups": [
        {"name": "service_trinityx", "rules": [{"alert": "A", "expr": "up == 0"}]}]}
    assert sorted(_held_files(tmp_path)) == ["trix.service.rules"]


@pytest.mark.parametrize("content", ["", "\n\n", "# nothing but a comment\n", "---\n",
                                     "---\n...\n", "#\n# Ansible managed\n#\n---\n",
                                     "groups:\n"],
                         ids=["empty", "blank-lines", "comments", "marker", "both-markers",
                              "comments-and-marker", "groups-with-nothing"])
def test_a_rule_file_that_holds_nothing_counts_as_empty(rig, tmp_path, monkeypatch, content):
    """
    A file with no document in it is one Prometheus loads as no groups, so it is answered
    as empty and the other file's groups are still answered, rather than being refused.
    """
    backend = _prometheus_rig(tmp_path, monkeypatch, {})
    (tmp_path / "trix.generic.rules").write_text(content, "utf-8")
    (tmp_path / "trix.service.rules").write_text(
        "groups:\n- name: trinityx\n  rules:\n  - alert: A\n    expr: up == 0\n", "utf-8")
    before = _held_files(tmp_path)

    assert backend.rules() == {"groups": [
        {"name": "service_trinityx", "rules": [{"alert": "A", "expr": "up == 0"}]}]}
    _nothing_stored_and_no_file_touched(tmp_path, before)


@pytest.mark.parametrize("name", ["trix.generic.rules", "trix.service.rules"])
@pytest.mark.parametrize("content", [
    None,
    b"\xff\xfe not text",
    b"groups: [\n",
    b"- name: trinityx\n",
    b"alerts: []\n",
    b"groups: {trinityx: []}\n",
    b"groups:\n- rules: []\n",
    b"groups:\n- name: trinityx\n  rules: up == 0\n",
], ids=["unreadable", "not-text", "not-yaml", "a-list", "no-groups", "groups-not-a-list",
        "a-group-without-a-name", "rules-not-a-list"])
def test_a_rule_file_that_cannot_be_taken_is_refused_by_name(rig, tmp_path, monkeypatch,
                                                           name, content):
    """
    A file that cannot be read, is not YAML or is not a rules document is refused with its
    name, and the other file's rules are not answered as if they were all there are.
    """
    from trixd.common.errors import BackendFailure

    backend = _prometheus_rig(tmp_path, monkeypatch, {})
    for each in ("trix.generic.rules", "trix.service.rules"):
        (tmp_path / each).write_text(
            "groups:\n- name: trinityx\n  rules:\n  - alert: A\n    expr: up == 0\n", "utf-8")
    faulty = tmp_path / name
    faulty.unlink()
    if content is None:
        # Root reads any file whatever its mode, so a directory stands in for one it cannot.
        faulty.mkdir()
    else:
        faulty.write_bytes(content)

    with pytest.raises(BackendFailure) as refused:
        backend.rules()

    assert str(faulty) in str(refused.value), refused.value
    assert refused.value.status_code == 502
    from trixd.utils import declarations
    assert declarations.read("prometheus", "rules", "", None) is None


def test_a_group_name_sent_twice_is_refused_before_it_is_stored(rig, tmp_path, monkeypatch):
    """
    Prometheus refuses a file that names a group twice, so a document that does would be
    stored, replicated and written, and then refused at every reload.
    """
    backend = _prometheus_rig(tmp_path, monkeypatch, {})
    kept = {"groups": [{"name": "generic", "rules": [{"alert": "A", "expr": "up == 0"}]}]}
    backend.rules(body=kept)
    before = _held_files(tmp_path)

    with pytest.raises(BadRequest) as refused:
        backend.rules(body={"groups": [
            {"name": "service_a", "rules": [{"alert": "B", "expr": "up == 0"}]},
            {"name": "generic", "rules": []},
            {"name": "service_a", "rules": [{"alert": "C", "expr": "up == 1"}]}]})

    assert "service_a" in str(refused.value), refused.value
    assert backend.rules() == kept, "the refused document was stored"
    assert _held_files(tmp_path) == before, "the refused document was written"


def test_rules_promtool_refuses_are_refused_before_they_are_stored(rig, tmp_path, monkeypatch):
    """
    Stored and written, one bad rule stops every later reload, and Prometheus itself at its
    next start.
    """
    from trixd.plugins.prometheus import backend as prometheus

    backend = _prometheus_rig(tmp_path, monkeypatch, {})
    tool = tmp_path / "promtool"
    tool.write_text("", encoding="utf-8")
    monkeypatch.setattr(prometheus, "PROMTOOL", (str(tool),))

    def run(argv, secret_input="", **_):
        """
        promtool over the files it is handed, or over its standard input without any.
        """
        texts = [secret_input] if argv[0] == str(tool) else []
        for path in argv[3:] if argv[0] == str(tool) else []:
            with open(path, encoding="utf-8") as handle:
                texts.append(handle.read())
        bad = any("undefined" in text for text in texts)
        return SimpleNamespace(ok=not bad, out="", err="not a valid duration" if bad else "")

    monkeypatch.setattr(prometheus.shell, "run", run)
    kept = {"groups": [{"name": "generic", "rules": [{"alert": "A", "expr": "up == 0"}]}]}
    backend.rules(body=kept)
    before = _held_files(tmp_path)

    told = _refusal_of(lambda: backend.rules(body={"groups": [
        {"name": "generic", "rules": [{"alert": "A", "expr": "up == 0", "for": "undefined"}]}]}))

    assert "not a valid duration" in told, told
    assert backend.rules() == kept, "the refused document was stored"
    assert _held_files(tmp_path) == before, "the refused document was written"


def test_a_directory_change_names_the_user_in_the_path_only(rig, client, headers, monkeypatch):
    """
    Changing a shell needs no username in the body: the path already names the user.
    """
    from trixd.plugins.directory import backend as directory

    monkeypatch.setattr(directory.shell, "run", lambda *a, **k: Ran("{}"))
    monkeypatch.setattr(directory.shell, "run_json", lambda *a, **k: {"uid": "carol"})
    answer = client.patch(f"{API_PREFIX}/directory/users/carol", json={"shell": "/bin/zsh"},
                          headers=headers)
    assert answer.status_code == 200, answer.text


def test_a_manager_sets_several_nodes_hardware_rules_in_one_call(rig, tmp_path, monkeypatch):
    """
    What alertx's save-nodes needs: per node, an answer of its own, a node Luna does not
    know refused by name, and Prometheus reloaded once for the lot.
    """
    from types import SimpleNamespace
    from trixd.plugins.prometheus import backend as prometheus

    known = {"node001": {"hostname": "node001.cluster", "group": "compute"},
             "node002": {"hostname": "node002.cluster", "group": "compute"}}
    backend = _prometheus_rig(tmp_path, monkeypatch, known)
    reloads = []
    monkeypatch.setattr(prometheus.shell, "run",
                        lambda *a, **k: reloads.append(a) or SimpleNamespace(ok=True, out="", err=""))

    def query(url, params=None, **_):
        """
        Prometheus, answering one memory part for whichever host is asked about.
        """
        host = params["query"].split('hostname="')[1].split('"')[0]
        result = [{"metric": {"hostname": host, "luna_group": "compute", "class": "memory",
                              "description": "DIMM", "product": "P", "vendor": "V",
                              "serial": "S"}}]
        return SimpleNamespace(status_code=200, json=lambda: {"data": {"result": result}})

    monkeypatch.setattr(prometheus.requests, "get", query)
    answer = backend.set_hw_rules({"nodes": [{"node": "node001", "force": True},
                                             {"node": "node002", "disabled": True},
                                             {"node": "node999"}]})
    by_node = {item["node"]: item for item in answer["nodes"]}
    assert by_node["node001"]["ok"] and by_node["node002"]["ok"]
    assert by_node["node999"] == {"node": "node999", "ok": False,
                                  "message": "not a node Luna knows"}
    assert len(reloads) == 1
    rule = backend.get_hw_rules("node002")["groups"][0]["rules"][0]
    assert rule["labels"]["disabled"] is True


def test_a_batch_is_not_recorded_as_applied_for_what_it_did_not_apply(rig, tmp_path,
                                                                     monkeypatch):
    """
    A replicating handler says what it did not do in the reserved `skipped` string, so the
    sender holds the row rather than recording the lot as applied. Both hw-rules write
    paths are asserted, and the two kinds of failure stay apart in what an operator reads.
    """
    from trixd.core.replication import applied, outbox
    from trixd.plugins.prometheus import backend as prometheus

    known = {"node001": {"hostname": "node001.cluster", "group": "compute"},
             "node002": {"hostname": "node002.cluster", "group": "compute"}}
    backend = _prometheus_rig(tmp_path, monkeypatch, known)

    def query(url, params=None, **_):
        """
        Prometheus, which has scraped node001 and has nothing for node002 yet.
        """
        host = params["query"].split('hostname="')[1].split('"')[0]
        result = [] if host.startswith("node002") else [
            {"metric": {"hostname": host, "luna_group": "compute", "class": "memory",
                        "description": "DIMM", "product": "P", "vendor": "V",
                        "serial": "S"}}]
        return SimpleNamespace(status_code=200, json=lambda: {"data": {"result": result}})

    monkeypatch.setattr(prometheus.requests, "get", query)
    asked = {"nodes": [{"node": "node001", "nhc": False},
                       {"node": "node002", "force": True},
                       {"node": "node999"}]}
    answer = backend.set_hw_rules(asked)

    by_node = {item["node"]: item for item in answer["nodes"]}
    assert by_node["node001"]["ok"], answer
    assert not by_node["node002"]["ok"] and not by_node["node999"]["ok"], answer
    turned_down = applied.declined(answer)
    assert turned_down != "", \
        f"a batch that applied only part of itself reads as applied: {answer}"
    assert turned_down.startswith("2 of 3"), \
        f"the decline does not say how much of the batch did not land: {turned_down}"
    # Both reasons reach whoever reads the refusal: a node this peer's Luna does not hold
    # and a host it has not scraped want different attention.
    assert "not a node Luna knows" in turned_down, turned_down
    assert "has not been scraped yet" in turned_down, turned_down
    assert applied.declined(backend.repair_hw_rules("node999")) != "", \
        "the single-node path stopped saying it declined"

    # A decline is deliberately not remembered, so the sweep's next offer runs the handler
    # again: what did apply has to read as unchanged rather than being written a second time.
    again = {item["node"]: item for item in backend.set_hw_rules(asked)["nodes"]}
    assert again["node001"]["changed"] is False, \
        f"the node that did apply was written again on the next offer: {again}"

    monkeypatch.setattr(outbox, "peers", lambda: ["ctrl2"])
    monkeypatch.setattr(outbox, "trust", lambda: False)
    monkeypatch.setattr(outbox, "peer_token", lambda *args, **kwargs: "token")
    monkeypatch.setattr(outbox, "held_token", lambda peer: "token")
    monkeypatch.setattr(outbox.requests, "post", lambda *args, **kwargs: SimpleNamespace(
        status_code=200, text="",
        json=lambda: {"applied": "prometheus hw-rules", "origin": "tester",
                      "result": answer}))

    outbox.submit("ctrl2", "prometheus", "hw-rules", "PATCH", {}, asked, "req-batch",
                  "tester")
    outbox._failures.clear()
    outbox._open.clear()
    try:
        result = outbox.drain("ctrl2")
    finally:
        outbox._failures.clear()
        outbox._open.clear()

    assert result["sent"] == 0, f"the partly applied batch was counted as sent: {result}"
    still = outbox.owed()["actions"]
    assert [one["path"] for one in still] == ["hw-rules"], \
        f"nothing is owed, so the batch was recorded as applied: {still}"
    assert "2 of 3" in still[0]["message"], still[0]["message"]


def test_a_decline_is_built_to_the_characters_the_sender_keeps(rig, tmp_path, monkeypatch):
    """
    A batch declining per node is bounded, and both causes still reach whoever reads it.

    One of the two reasons names the node it is about, so a set of them deduplicates
    nothing: a cluster that Prometheus has not scraped yet declines every node with its own
    sentence. Built whole and cut by the sender, the characters go on node names and the
    other cause - a node this controller's Luna has not got - never arrives, which is the
    one that wants different attention.
    """
    from trixd.core.replication import applied
    from trixd.plugins.prometheus import backend as prometheus

    def query(url, params=None, **_):
        """
        Prometheus, which has scraped nothing.
        """
        return SimpleNamespace(status_code=200, json=lambda: {"data": {"result": []}})

    known = {f"node{index:03d}": {"hostname": f"node{index:03d}.cluster", "group": "compute"}
             for index in range(30)}
    backend = _prometheus_rig(tmp_path, monkeypatch, known)
    monkeypatch.setattr(prometheus.requests, "get", query)
    answer = backend.set_hw_rules({
        "nodes": [{"node": name, "force": True} for name in sorted(known)]
                 + [{"node": f"gone{index:03d}"} for index in range(30)]})

    # The precondition: sixty entries really declined, thirty for each cause, so the
    # sentence below is built from both of them and from one reason per node.
    reasons = [item.get("message") for item in answer["nodes"] if not item.get("ok")]
    assert len(reasons) == 60, f"the batch did not decline what this is about: {reasons}"
    assert len([one for one in reasons if "not a node Luna knows" in one]) == 30, reasons
    assert len(set(reasons)) == 31, f"the reasons are not one per node plus one: {reasons}"

    said = answer["skipped"]
    assert said == applied.declined(answer), \
        f"the sender cuts {len(said) - len(applied.declined(answer))} characters off a " \
        f"sentence of {len(said)} built past what it keeps"
    assert said.startswith("60 of 60"), f"the count no longer says how much: {said!r}"
    assert "not a node Luna knows" in said, \
        f"the cause shared by thirty nodes is crowded out by one sentence each: {said!r}"
    assert "has not been scraped yet" in said, said


def test_a_reason_longer_than_the_budget_does_not_take_the_count_with_it(rig, tmp_path,
                                                                        monkeypatch):
    """
    One reason can be longer than the whole budget on its own: a batch met by a Prometheus
    that is not answering declines with the transport error inside it. Built past the budget
    and cut at the end, that reason spends every character and the count of what did not fit
    is cut away with it - so the sender records a sentence stopping mid-word that says
    nothing about the second cause, which is the defect the budget was built against.
    """
    from trixd.core.replication import applied
    from trixd.plugins.prometheus import backend as prometheus

    def away(url, params=None, **_):
        """
        Prometheus, not answering, as requests reports one.
        """
        raise prometheus.requests.exceptions.ConnectionError(
            "HTTPConnectionPool(host='127.0.0.1', port=9): Max retries exceeded with url: "
            "/api/v1/query (Caused by NewConnectionError('<urllib3.connection."
            "HTTPConnection object: Failed to establish a new connection: [Errno 111] "
            "Connection refused'))")

    known = {f"node{index:03d}": {"hostname": f"node{index:03d}.cluster", "group": "compute"}
             for index in range(30)}
    backend = _prometheus_rig(tmp_path, monkeypatch, known)
    monkeypatch.setattr(prometheus.requests, "get", away)
    answer = backend.set_hw_rules({
        "nodes": [{"node": name, "force": True} for name in sorted(known)]
                 + [{"node": f"gone{index:03d}"} for index in range(10)]})

    # The preconditions, before the sentence is read: forty entries declined for two causes,
    # and the commoner of the two carries a reason longer than the whole budget.
    reasons = [item.get("message") for item in answer["nodes"] if not item.get("ok")]
    assert len(reasons) == 40, f"the batch did not decline what this is about: {reasons}"
    assert len([one for one in reasons if "not a node Luna knows" in one]) == 10, reasons
    assert len(max(reasons, key=len)) > applied.KEPT, \
        f"no reason here outruns the budget, so this proves nothing: {sorted(reasons)[0]}"

    said = answer["skipped"]
    assert said == applied.declined(answer), \
        f"the sender cuts {len(said) - len(applied.declined(answer))} characters off a " \
        f"sentence of {len(said)} built past what it keeps"
    assert said.endswith(prometheus.MORE.format(count=1)), \
        f"one long reason spent the budget and took the count of the rest with it: {said!r}"


def _sentence_makers(source: str) -> set:
    """
    The functions one module defines that say they answer a string.

    A handler may build its sentence in a helper beside it, and the annotation is the only
    statement in the tree of what comes back; one without an annotation is not read as a
    sentence, so this gains nothing by being guessed at.
    """
    import ast

    return {node.name for node in ast.walk(ast.parse(source))
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and isinstance(node.returns, ast.Name) and node.returns.id == "str"}


def _a_sentence(node, makers=frozenset()) -> bool:
    """
    Whether one expression can only be a string, given the sentence makers beside it.

    Conservative on purpose: an expression this cannot see through counts as not a
    sentence, because what it guards is a decline the sender never reads.
    """
    import ast

    if isinstance(node, ast.Constant):
        return isinstance(node.value, str)
    if isinstance(node, ast.JoinedStr):
        return True
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Add, ast.Mod)):
        # One string operand is enough: the other being a list is a TypeError at the
        # handler, not a decline that reads as applied at the sender.
        return _a_sentence(node.left, makers) or _a_sentence(node.right, makers)
    if isinstance(node, ast.IfExp):
        return _a_sentence(node.body, makers) and _a_sentence(node.orelse, makers)
    if isinstance(node, ast.Call):
        if isinstance(node.func, ast.Attribute) and node.func.attr in ("join", "format"):
            return True
        return isinstance(node.func, ast.Name) and (node.func.id == "str"
                                                    or node.func.id in makers)
    return False


def _skipped_answers(source: str) -> list:
    """
    Every `skipped` one module answers, as (function, line, the value expression).

    A dict literal, a dict(skipped=...) and an assignment into the key, which is every
    shape the tree writes one in.
    """
    import ast

    found = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        for inner in ast.walk(node):
            if isinstance(inner, ast.Dict):
                found += [(node.name, value.lineno, value)
                          for key, value in zip(inner.keys, inner.values)
                          if isinstance(key, ast.Constant) and key.value == "skipped"]
            elif isinstance(inner, ast.keyword) and inner.arg == "skipped":
                found.append((node.name, inner.value.lineno, inner.value))
            elif isinstance(inner, ast.Assign) and any(
                    isinstance(target, ast.Subscript)
                    and isinstance(target.slice, ast.Constant)
                    and target.slice.value == "skipped" for target in inner.targets):
                found.append((node.name, inner.value.lineno, inner.value))
    return found


def test_a_sentence_is_told_from_a_list_before_the_tree_is_swept():
    """
    The sweep below is worth exactly what the reader behind it is worth: one that called
    every expression a string would pass over any tree at all, including the one this is
    here to refuse. Pinned in both directions, on the shapes a handler writes.
    """
    for text, sentence in (('{"skipped": "not in Luna"}', True),
                           ('{"skipped": f"{len(no)} of {len(all)}"}', True),
                           ('{"skipped": f"{len(no)} of {len(all)}: " + "; ".join(why)}', True),
                           ('{"skipped": str(left_out)}', True),
                           ('{"skipped": "left out: %s" % left_out}', True),
                           ('{"skipped": left_out}', False),
                           ('{"skipped": ["node001", "node002"]}', False),
                           ('{"skipped": len(left_out)}', False),
                           ('{"skipped": sorted(one["name"] for one in left_out)}', False),
                           ('answer["skipped"] = left_out', False),
                           ('dict(nodes=0, skipped=left_out)', False)):
        answers = _skipped_answers(f"def handler(answer):\n    {text}\n")
        assert len(answers) == 1, f"{text} was not read as one answer: {answers}"
        assert _a_sentence(answers[0][2]) is sentence, text

    # And a helper beside the handler, read through what it says it answers and no further:
    # a decline built in one is still a sentence, and one that says nothing is not.
    for says, sentence in (("-> str", True), ("-> list", False), ("", False)):
        module = (f"def why(left_out) {says}:\n    return str(left_out)\n\n"
                  f"def handler(answer):\n    return {{'skipped': why(answer)}}\n")
        answers = _skipped_answers(module)
        assert len(answers) == 1, f"{says} was not read as one answer: {answers}"
        assert _a_sentence(answers[0][2], _sentence_makers(module)) is sentence, says


def test_no_replicating_handler_answers_skipped_as_anything_but_a_sentence():
    """
    A decline reaches the sender through the reserved `skipped` string and nowhere else, so
    a handler answering a list or a count on a replicating endpoint declines where nothing
    can see it and the call is recorded as applied on both controllers. Both sides are read
    from the tree - which endpoints replicate from every shipped manifest, what their
    handlers answer from every module of those plugins - so the next endpoint to declare
    `replicate`, and the next handler to answer `skipped`, arrive here with nothing to
    remember. A handler building its sentence in a helper is read through what that helper
    says it answers, which is why a helper without an annotation reaches here as a refusal.
    """
    import ast
    import glob
    import os

    import yaml

    import trixd
    from trixd.core.plugins.manifest import parse

    manifests = sorted(glob.glob(os.path.join(
        os.path.dirname(trixd.__file__), "plugins", "*", "manifest.yaml")))
    assert manifests, "no shipped plugin was found, so this proves nothing"

    replicating = {}
    for path in manifests:
        with open(path, encoding="utf-8") as handle:
            declared = parse(yaml.safe_load(handle))
        handlers = {endpoint.handler for endpoint in declared.endpoints
                    if endpoint.replicate and endpoint.handler}
        if handlers:
            replicating[os.path.dirname(path)] = handlers
    assert replicating, "no shipped endpoint declares replicate, so this proves nothing"

    answers, offenders = [], []
    for directory, handlers in sorted(replicating.items()):
        for module in sorted(glob.glob(os.path.join(directory, "**", "*.py"),
                                       recursive=True)):
            with open(module, encoding="utf-8") as handle:
                source = handle.read()
            makers = _sentence_makers(source)
            for function, line, value in _skipped_answers(source):
                if function not in handlers:
                    continue
                answers.append(f"{function} at {module}:{line}")
                if not _a_sentence(value, makers):
                    offenders.append(f"{function} at {module}:{line} answers "
                                     f"skipped as {ast.unparse(value)}")
    assert answers, ("no replicating handler answers skipped at all, so this proves "
                     "nothing: either the reserved key went out of use or a handler is "
                     "no longer where its plugin's manifest says it is")
    assert offenders == [], ("a replicating handler declines where the sender cannot read "
                             "it:\n" + "\n".join(sorted(offenders)))

def test_a_node_name_that_could_leave_the_rules_directory_is_refused(rig, tmp_path, monkeypatch):
    """
    The name ends up in a file name, so anything but a plain host name is a 400.
    """
    from trixd.common.errors import BadRequest

    backend = _prometheus_rig(tmp_path, monkeypatch, {})
    with pytest.raises(BadRequest):
        backend.set_hw_rules({"nodes": [{"node": "../../etc/passwd"}]})


def test_the_hardware_rules_route_admits_a_manager_and_not_an_operator(rig, client, headers):
    """
    Regenerating rules or switching a node's alerts off is a change, so it needs manager.
    """
    from trixd.core.plugins import manifest as manifests

    path = os.path.join(os.path.dirname(prometheus_module_file()), "manifest.yaml")
    parsed = manifests.parse(manifests.read_yaml(path))
    route = [e for e in parsed.endpoints if e.path == "hw-rules" and "PATCH" in e.methods]
    assert [e.minimum for e in route] == ["manager"]


def prometheus_module_file() -> str:
    """
    Where the shipped prometheus plugin lives.
    """
    from trixd.plugins.prometheus import backend as prometheus
    return prometheus.__file__


def test_a_custom_plugin_lives_outside_the_package_and_loads(rig, client, headers):
    """
    A plugin in CUSTOM_DIRECTORY loads beside the shipped ones, and an upgrade, which only
    replaces the package, never touches it.
    """
    from trixd.common.settings import current as settings
    from trixd.core.plugins import loader, scaffold

    custom = settings().plugins.custom_directory
    scaffold.new("hello", custom)
    assert loader.discover()["hello"].startswith(custom)
    assert loader.load(rig, "hello").state == "loaded"
    assert client.get(f"{API_PREFIX}/hello", headers=headers).status_code == 200


def test_a_manifest_that_could_not_work_is_refused_at_load(rig):
    """
    Four shapes that were accepted and then went wrong somewhere the author would not look.

    A duplicate path and verb: Starlette matches the first, so the second handler is dead
    code its author believes is serving. A render with a path variable or a query parameter:
    the reader takes no arguments, so one document answers for every value and the producer
    is never told which was asked for. A node endpoint whose path carries none of the names
    the gate binds to: the binding is skipped in silence and one node's token is good for
    another node's data. A path variable called body, caller or request: the handler is
    handed the path's value where it expects the caller and answers 500 on its first call.

    Each was reachable only through the command-line check, which a reload does not run, or
    through nothing at all.
    """
    from trixd.common.errors import PluginRefused
    from trixd.core.plugins import manifest as manifests

    base = {"plugin": "probe", "backend": "backend.Backend"}
    for endpoints, because in (
            ([{"path": "renders/thing/<network>", "methods": ["GET"], "minimum": "none",
               "handler": "render_thing",
               "render": {"inputs": ["luna.node"], "serve": "json"}}], "path variable"),
            ([{"path": "renders/thing", "methods": ["GET"], "minimum": "none",
               "handler": "render_thing", "query": {"since": {"type": "string"}},
               "render": {"inputs": ["luna.node"], "serve": "json"}}], "query parameter"),
            ([{"path": "rules/<thing>", "methods": ["PATCH"], "handler": "write",
               "token": "node"}], "node token"),
            ([{"path": "metrics/<caller>", "methods": ["GET"], "handler": "read",
               "public": True}], "path variable caller")):
        with pytest.raises(PluginRefused) as refusal:
            manifests.parse({**base, "endpoints": endpoints})
        assert because in str(refusal.value), (because, str(refusal.value))

    # And the shapes that must still load, so this cannot pass by refusing everything: a
    # node endpoint that does carry the variable, and a render with neither.
    sound = manifests.parse({**base, "endpoints": [
        {"path": "rules/<node>", "methods": ["PATCH"], "handler": "write", "token": "node"},
        {"path": "renders/thing", "methods": ["GET"], "minimum": "none",
         "handler": "render_thing",
         "render": {"inputs": ["luna.node"], "serve": "json"}},
        {"path": "nodes", "methods": ["GET", "POST"], "handler": "nodes",
         "minimum": "manager"}]})
    assert manifests.duplicates(sound) == [], "one path with two verbs is not a duplicate"

    # A duplicate is collected rather than raised, because the command-line check lists
    # every problem it can find in one run and a refusal from the parse ends that at the
    # first one. The load path refuses on what it collects, which is the next test.
    twice = manifests.parse({**base, "endpoints": [
        {"path": "nodes", "methods": ["POST"], "handler": "create", "minimum": "manager"},
        {"path": "nodes", "methods": ["POST"], "handler": "replace", "minimum": "manager"}]})
    assert manifests.duplicates(twice) == ["POST nodes is declared twice"], \
        manifests.duplicates(twice)


def test_a_declaration_the_route_would_ignore_is_refused_beside_its_neighbours():
    """
    Two more shapes of the same kind as the refusals they sit next to.

    A render that also declares a body schema, or a verb that is not a read: the reader
    behind a render is handed neither. The body is built, documented and checked, and then
    dropped on the way in; the write reaches that same reader, which answers what was last
    rendered. That is the path variable and the query parameter again, which are refused
    already. A public or forwarded endpoint that also takes a node token: neither is bound
    with a guard in front of it, so the token is never asked for and never bound to the node
    its path names - the route is open to anyone while the manifest says a node token. It is
    a path carrying one of the node names that gets here; one without is refused already,
    for the other half of the same reason.

    And a declared minimum on any of the three routes that cannot check one: the gate reads
    it on a guarded user-token route and nowhere else, so the manifest and the document a
    plugin author reads name a role that admits everyone.
    """
    from trixd.common.errors import PluginRefused
    from trixd.core.plugins import manifest as manifests

    base = {"plugin": "probe", "backend": "backend.Backend",
            "schemas": {"change": {"name": {"type": "string"}}}}
    for endpoints, because in (
            ([{"path": "renders/thing", "methods": ["GET"], "minimum": "none",
               "handler": "render_thing", "schema": "change",
               "render": {"inputs": ["luna.node"], "serve": "json"}}],
             "cannot also declare schema change"),
            ([{"path": "renders/thing", "methods": ["GET", "POST"], "minimum": "none",
               "handler": "render_thing",
               "render": {"inputs": ["luna.node"], "serve": "json"}}],
             "cannot also serve POST"),
            ([{"path": "metrics/<node>", "methods": ["GET"], "handler": "read",
               "public": True, "token": "node"}],
             "is public and takes a node token"),
            ([{"path": "metrics/<node>", "methods": ["GET"], "handler": "read",
               "forward": True, "token": "node"}],
             "is forward and takes a node token"),
            ([{"path": "metrics", "methods": ["GET"], "handler": "read",
               "public": True, "minimum": "manager"}],
             "is public and declares minimum manager"),
            ([{"path": "<path:rest>", "methods": ["GET"], "handler": "forward",
               "forward": True, "minimum": "manager"}],
             "is forward and declares minimum manager"),
            ([{"path": "rules/<node>", "methods": ["PATCH"], "handler": "write",
               "token": "node", "minimum": "manager"}],
             "is on a node token and declares minimum manager")):
        with pytest.raises(PluginRefused) as refusal:
            manifests.parse({**base, "endpoints": endpoints})
        assert because in str(refusal.value), (because, str(refusal.value))

    # And what these must not take with them, so neither can pass by refusing everything:
    # a schema on the write that declares it, a render that only reads, a public read, a
    # forwarded route on the token kind it does take, and a node token behind the gate -
    # the last three being the shapes that carry no minimum, which is what they may not
    # be refused for.
    sound = manifests.parse({**base, "endpoints": [
        {"path": "thing", "methods": ["PATCH"], "handler": "write", "schema": "change",
         "minimum": "manager"},
        {"path": "renders/thing", "methods": ["GET"], "minimum": "none",
         "handler": "render_thing",
         "render": {"inputs": ["luna.node"], "serve": "json"}},
        {"path": "metrics", "methods": ["GET"], "handler": "read", "public": True},
        {"path": "<path:rest>", "methods": ["GET"], "handler": "forward", "forward": True},
        {"path": "rules/<node>", "methods": ["PATCH"], "handler": "write",
         "token": "node"}]})
    assert len(sound.endpoints) == 5, "five shapes that have to go on loading"


def test_a_render_must_say_whether_it_writes_or_only_serves(rig):
    """
    One word carried two jobs. A render either builds a document in memory and serves it,
    or makes files on disk agree with the state and reloads what reads them - and the
    manifest said only whether it served, which is not the same question: the slurm and
    genders renders do both, and what they serve is a report of the last write.

    `reconcile` is the word for it, and these are the two shapes that then say neither job.
    Left out it is derived as `serve` was read before the field existed, so a manifest
    written against the older schema loads unchanged and means what it meant.
    """
    from trixd.common.errors import PluginRefused
    from trixd.core.plugins import manifest as manifests

    base = {"plugin": "probe", "backend": "backend.Backend"}

    def one(render: dict) -> dict:
        return {**base, "endpoints": [{"path": "renders/thing", "methods": ["GET"],
                                       "minimum": "none", "handler": "render_thing",
                                       "render": render}]}

    # First, and before anything the new field is in: both shapes an older manifest can
    # carry still parse. A refusal that caught these would stop a shipped plugin loading,
    # which is worse than the ambiguity it was added for.
    for older in ({"inputs": ["luna.node"], "serve": "json"}, {"inputs": ["luna.node"]}):
        assert manifests.parse(one(older)).endpoints[0].render is not None, older

    for render, because in (
            # Declared pure and serving nothing: it writes no file and answers no route, so
            # it runs on every wake and an author has nothing at all to look at.
            ({"inputs": ["luna.node"], "reconcile": False},
             "no effect an author could observe"),
            # A service named by something that never reaches one.
            ({"inputs": ["luna.node"], "serve": "json", "reloads": ["slurm"]},
             "only a reconcile reaches a service")):
        with pytest.raises(PluginRefused) as refusal:
            manifests.parse(one(render))
        assert because in str(refusal.value), (because, str(refusal.value))

    # And the derivation itself, last: a render that serves is taken as pure and one that
    # serves nothing as a reconcile, which is what `serve` alone used to mean.
    assert manifests.parse(one({"inputs": ["luna.node"],
                                "serve": "json"})).endpoints[0].render.reconciles is False
    assert manifests.parse(one({"inputs": ["luna.node"]})).endpoints[0].render.reconciles
    # A reconcile may serve, which is the pair neither half derives.
    both = manifests.parse(one({"inputs": ["luna.node"], "serve": "json",
                                "reconcile": True, "reloads": ["slurm"]}))
    assert both.endpoints[0].render.reconciles, "a reconcile that serves is still one"


def test_every_shipped_render_says_which_of_the_two_jobs_it_does(rig):
    """
    Enumerated from the manifests rather than listed here, so a render added later has to
    say which it is instead of inheriting whatever `serve` happens to imply. The derivation
    is there for a manifest written before the field; ours have no reason to lean on it.
    """
    import glob as globbing

    import yaml

    here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    renders = {}
    for found in sorted(globbing.glob(os.path.join(here, "trixd/plugins/*/manifest.yaml"))):
        with open(found, encoding="utf-8") as handle:
            document = yaml.safe_load(handle)
        for endpoint in document.get("endpoints") or []:
            if endpoint.get("render"):
                renders[f"{document['plugin']}/{endpoint['path']}"] = endpoint["render"]
    assert len(renders) >= 4, f"the manifests declared no renders to check: {renders}"

    undeclared = sorted(key for key, spec in renders.items() if "reconcile" not in spec)
    assert undeclared == [], f"shipped renders that do not say which job they do: {undeclared}"

    # And a reconcile is the only one that may name a service, which the parser refuses the
    # other way round: this is the shipped set agreeing with it.
    wrong = sorted(key for key, spec in renders.items()
                   if spec.get("reloads") and not spec.get("reconcile"))
    assert wrong == [], f"pure renders naming a service they reload: {wrong}"


def test_every_shipped_package_file_declares_what_its_plugin_needs(rig):
    """
    A plugin's package.yaml is what the installer reads to put the plugin's own
    prerequisites on a controller, and it is the only place they are written down. Driven
    from the tree rather than listed here, so a plugin that gains one has to say the same
    things in the same words: a plugin whose manifest named a dependency nothing declared
    is exactly what these replaced.

    What a plugin's own account, limits and steps are stays with that plugin's tests; this
    is the shape every one of them shares.
    """
    import glob as globbing

    import yaml

    here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    found = sorted(globbing.glob(os.path.join(here, "trixd/plugins/*/package.yaml")))
    assert len(found) >= 2, f"no plugin package files to check: {found}"

    for source in found:
        folder = os.path.basename(os.path.dirname(source))
        with open(source, encoding="ascii") as handle:
            package = yaml.safe_load(handle)
        assert set(package) == {"name", "version", "description", "depends", "runs_as",
                                "creates", "preflight", "steps", "checklist"}, folder
        assert package["name"] == folder, source
        assert set(package["steps"]) == {"install", "start", "stop", "remove"}, folder
        for argv in package["preflight"] + [a for step in package["steps"].values()
                                            for a in step]:
            assert isinstance(argv, list) and all(isinstance(word, str) for word in argv), argv
            assert os.path.isabs(argv[0]), argv
        for item in package["checklist"]:
            test, name = item["test"].split("::")
            with open(os.path.join(here, test), encoding="utf-8") as handle:
                assert f"def {name}(" in handle.read(), item["test"]


def test_the_slurm_and_genders_plugins_send_no_write_to_the_other_controller():
    """
    Both write files the installer puts on the shared tree, which the two controllers reach
    as one file, so a route of theirs declaring `replicate` would only have the peer write
    the same bytes again. Read from the manifests, so a route added later is asked too.

    This pins the default: nothing here is new, and it passes on the code it was written for.
    """
    import trixd
    from trixd.core.plugins import manifest as manifests

    for plugin in ("slurm", "genders"):
        path = os.path.join(os.path.dirname(trixd.__file__), "plugins", plugin, "manifest.yaml")
        endpoints = manifests.parse(manifests.read_yaml(path)).endpoints
        assert any(one.render for one in endpoints) and any(
            not one.render and "POST" in one.methods for one in endpoints), \
            f"{plugin} declares no render or no write, so this proves nothing"
        assert [one.path for one in endpoints if one.replicate] == [], plugin


def test_a_read_of_a_render_never_runs_the_producer_that_writes_its_files(rig, tmp_path):
    """
    The half of the split that is structural rather than declared: the route behind a
    `serve` is the engine's reader, which hands back the last result, so a GET reaches no
    file and no service however much the producer writes. That is what lets a reconcile
    serve a report of itself without a poll turning into a write.

    Nothing here is new, so this does not fail against the code it was written for: it pins
    a property the split now states in the manifest, against a reader that could one day be
    taught to produce on demand.
    """
    from trixd.core.plugins.manifest import Render
    from trixd.core.render.engine import current as renders

    sentinel = os.path.join(str(tmp_path), "written-by-the-producer")
    ran = []

    def produce() -> dict:
        ran.append(1)
        with open(sentinel, "w", encoding="utf-8") as handle:
            handle.write("x")
        return {"runs": len(ran)}

    item = renders().register("probe", "renders/thing",
                              Render(inputs=["luna.node"], serve="json", reconcile=True),
                              produce)
    try:
        # The setup, before the measurement: the producer does write, so a reader that ran
        # it would leave the file behind. Without this the test passes on a producer that
        # never worked.
        assert renders().run(item) is True, "the producer did not run at all"
        assert os.path.exists(sentinel), "the producer wrote no file, so nothing is proven"
        os.remove(sentinel)
        # Counted from here rather than from zero: registering produces too, once the
        # first pass over every render has happened.
        served, before = item.document, len(ran)

        read = renders().reader("probe", "renders/thing")
        for _ in range(3):
            assert read() == served, "the reader answered something it did not store"
        assert len(ran) == before, f"a read ran the producer {len(ran) - before} more time(s)"
        assert not os.path.exists(sentinel), "a read wrote the producer's file"
    finally:
        renders().forget("probe")


def test_loading_a_plugin_that_declares_a_verb_twice_is_refused(rig, tmp_path):
    """
    Starlette matches the first of two routes with the same path and verb, so the second
    handler is dead code its author believes is serving. Only the command-line check found
    it, and a reload does not run that - so the way this actually reaches anyone is a
    reload that says it loaded.
    """
    from trixd.common.errors import PluginRefused
    from trixd.core.plugins import loader

    plugin = tmp_path / "plugins" / "twofold"
    plugin.mkdir()
    (plugin / "manifest.yaml").write_text(
        "plugin: twofold\nbackend: backend\nendpoints:\n"
        "  - path: nodes\n    methods: [POST]\n    minimum: manager\n    handler: create\n"
        "  - path: nodes\n    methods: [POST]\n    minimum: manager\n    handler: replace\n",
        encoding="utf-8")
    (plugin / "backend.py").write_text(
        'class Backend:\n    """Two handlers for one route."""\n\n'
        '    def create(self, body: dict = None):\n        """One."""\n        return {}\n\n'
        '    def replace(self, body: dict = None):\n        """The other."""\n        return {}\n',
        encoding="utf-8")

    with pytest.raises(PluginRefused, match="declared twice"):
        loader.load(rig, "twofold")


# Accepts only when nothing has yet, so the same backend serves whether the daemon or the
# handler accepts the socket.
ACCEPT_ONCE = (
    '        if websocket.application_state == WebSocketState.CONNECTING:\n'
    '            await websocket.accept()\n')

TALKER = (
    'from starlette.websockets import WebSocketState\n\n\n'
    'class Backend:\n    """Echoes one frame, reversed."""\n\n'
    '    async def talk(self, websocket):\n        """Hold the socket for one frame."""\n'
    + ACCEPT_ONCE +
    '        await websocket.send_bytes((await websocket.receive_bytes())[::-1])\n'
    '        await websocket.close()\n')

SAYS_WHO = (
    'from starlette.websockets import WebSocketDisconnect, WebSocketState\n\n\n'
    'class Backend:\n    """Answers every frame with who is on the socket."""\n\n'
    '    async def talk(self, websocket, caller=None):\n        """Until the client leaves."""\n'
    + ACCEPT_ONCE +
    '        try:\n'
    '            while True:\n'
    '                await websocket.receive_text()\n'
    '                await websocket.send_text(getattr(caller, "name", "nobody"))\n'
    '        except WebSocketDisconnect:\n'
    '            return\n')

CLOSER = (
    'import asyncio\n\n'
    'from starlette.websockets import WebSocketDisconnect, WebSocketState\n\n\n'
    'class Backend:\n    """Holds its sockets and closes them when it is let go of."""\n\n'
    '    def __init__(self):\n        """Nothing open yet."""\n        self.open = []\n\n'
    '    async def talk(self, websocket):\n        """Hold the socket until it is closed."""\n'
    + ACCEPT_ONCE +
    '        self.open.append((asyncio.get_running_loop(), websocket))\n'
    '        await websocket.send_text("held")\n'
    '        try:\n'
    '            while True:\n'
    '                await websocket.receive_text()\n'
    '                await websocket.send_text("still here")\n'
    '        except (WebSocketDisconnect, RuntimeError):\n'
    '            return\n\n'
    '    def close(self):\n'
    '        """From the loader\'s thread, onto the loop each socket is on."""\n'
    '        for loop, websocket in self.open:\n'
    '            asyncio.run_coroutine_threadsafe(websocket.close(1012), loop).result(5)\n')


def _talker(tmp_path, backend: str = TALKER, declared: str = "    public: true\n") -> str:
    """
    A plugin with one WebSocket endpoint, where the rig looks for plugins.
    """
    plugin = tmp_path / "plugins" / "talker"
    plugin.mkdir()
    (plugin / "manifest.yaml").write_text(
        "plugin: talker\nbackend: backend\nendpoints:\n"
        "  - path: ws\n    websocket: true\n    handler: talk\n" + declared,
        encoding="utf-8")
    (plugin / "backend.py").write_text(backend, encoding="utf-8")
    return str(plugin)


def _refusal(attempt) -> str:
    """
    What a load or a parse was refused with, or None when it went through.
    """
    from trixd.common.errors import PluginRefused

    try:
        attempt()
    except PluginRefused as error:
        return error.message
    return None


def _ended(socket, *frames: str, wait: float = 5.0):
    """
    Send the frames, then the close code and reason the daemon ended the socket with, or
    the answer it gave instead. A socket left open fails the test rather than hanging it.
    """
    from starlette.websockets import WebSocketDisconnect

    said = []

    def converse() -> None:
        """
        One exchange, on a thread the test does not wait on for ever.
        """
        try:
            for frame in frames:
                socket.send_text(frame)
            said.append(socket.receive_text())
        except WebSocketDisconnect as closed:
            said.append((closed.code, closed.reason))

    thread = threading.Thread(target=converse, daemon=True)
    thread.start()
    thread.join(wait)
    assert said, f"nothing came back within {wait}s: the socket was left open"
    return said[0]


def _reader_token(client, headers) -> str:
    """
    A token for a login that holds reader and nothing more.
    """
    answer = client.put(f"{API_PREFIX}/identity/users/rita",
                        json={"password": "pw", "role": "reader"}, headers=headers)
    assert answer.status_code == 200, answer.text
    answer = client.post(f"{API_PREFIX}/auth/token", json={"username": "rita", "password": "pw"})
    assert answer.status_code == 201, answer.text
    return answer.json()["token"]


def _audited(outcome: str) -> list:
    """
    The (principal, detail) of every WebSocket row in the audit trail with this outcome.
    """
    from trixd.core.security import audit
    from trixd.db import engine as database
    from trixd.db import models

    audit.flush()
    handle = database.session()
    try:
        return [(row.principal, row.detail) for row in handle.query(models.Audit).filter(
            models.Audit.outcome == outcome, models.Audit.action == "WEBSOCKET").all()]
    finally:
        handle.close()


def test_a_websocket_endpoint_is_served_by_the_backends_coroutine(rig, client, tmp_path):
    """
    A public socket opens with no token and the handler holds it.
    """
    from trixd.core.plugins import loader

    _talker(tmp_path)
    loader.load(rig, "talker")
    with client.websocket_connect(f"{API_PREFIX}/talker/ws") as socket:
        socket.send_bytes(b"abc")
        assert socket.receive_bytes() == b"cba"


def test_a_public_websocket_hands_its_handler_no_caller(rig, client, tmp_path):
    """
    public is the opt-out: no first message is read as a token, and nobody is the caller.
    """
    from trixd.core.plugins import loader

    _talker(tmp_path, SAYS_WHO)
    loader.load(rig, "talker")
    with client.websocket_connect(f"{API_PREFIX}/talker/ws") as socket:
        assert _ended(socket, "not a token") == "nobody"


def test_a_guarded_websocket_admits_the_token_its_first_message_carries(rig, client, token,
                                                                       tmp_path):
    """
    The first message is the token, judged as a route's is; the handler gets the caller,
    and the grant is in the audit trail.
    """
    from trixd.core.plugins import loader

    _talker(tmp_path, SAYS_WHO, "    minimum: manager\n")
    refusal = _refusal(lambda: loader.load(rig, "talker"))
    assert refusal is None, f"a guarded websocket was refused: {refusal}"
    with client.websocket_connect(f"{API_PREFIX}/talker/ws") as socket:
        assert _ended(socket, token, "who") == "tester"
    assert any(who == "tester" for who, _ in _audited("granted")), "the grant was not audited"


@pytest.mark.parametrize("sends, said", [
    ("garbage", "invalid"),
    ("reader", "needs manager"),
    ("node", "node token"),
    (None, "no token in time"),
])
def test_a_guarded_websocket_is_closed_with_1008_on_a_refusal(rig, client, headers, tmp_path,
                                                              monkeypatch, sends, said):
    """
    A bad token, a role under the minimum, a node token and silence past the deadline each
    close the socket as policy, and the handler never runs.
    """
    from trixd.core.plugins import binder, loader
    from trixd.core.security import tokens

    monkeypatch.setattr(binder, "FIRST_MESSAGE_WAIT", 0.2, raising=False)
    _talker(tmp_path, SAYS_WHO, "    minimum: manager\n")
    refusal = _refusal(lambda: loader.load(rig, "talker"))
    assert refusal is None, f"a guarded websocket was refused: {refusal}"
    frames = {"garbage": ["garbage"], "reader": [_reader_token(client, headers)],
              "node": [tokens.mint("node001", kind="node", node="node001")], None: []}[sends]
    with client.websocket_connect(f"{API_PREFIX}/talker/ws") as socket:
        ended = _ended(socket, *frames)
    assert ended[0] == 1008, f"not closed as policy: {ended}"
    assert said in ended[1], ended
    if sends == "reader":
        assert ("rita", "needs manager, holds reader") in _audited("refused")


def test_a_plugin_holds_no_more_sockets_than_its_ceiling(rig, client, tmp_path, monkeypatch):
    """
    Past the ceiling a connect is closed with 1013, and a socket that ends gives its place
    back.
    """
    from trixd.core.plugins import binder, loader

    monkeypatch.setattr(binder, "SOCKETS_PER_PLUGIN", 1, raising=False)
    _talker(tmp_path, SAYS_WHO)
    loader.load(rig, "talker")
    url = f"{API_PREFIX}/talker/ws"
    with client.websocket_connect(url) as first:
        assert _ended(first, "hello") == "nobody"
        with client.websocket_connect(url) as second:
            ended = _ended(second, "hello")
        assert isinstance(ended, tuple) and ended[0] == 1013, f"a second socket was held: {ended}"
    with client.websocket_connect(url) as again:
        assert _ended(again, "hello") == "nobody", "the place was not given back"


def test_an_unload_ends_an_open_socket_and_a_new_connect_fails(rig, client, tmp_path):
    """
    The routes going does not end a socket; the backend's close() does, and nothing
    answers the path afterwards.
    """
    from starlette.websockets import WebSocketDisconnect

    from trixd.core.plugins import loader

    _talker(tmp_path, CLOSER)
    loader.load(rig, "talker")
    url = f"{API_PREFIX}/talker/ws"
    with client.websocket_connect(url) as socket:
        assert socket.receive_text() == "held"
        loader.unload(rig, "talker")
        ended = _ended(socket, "anyone?")
    assert isinstance(ended, tuple) and ended[0] == 1012, f"the open socket outlived it: {ended}"
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect(url) as late:
            late.receive_text()


@pytest.mark.parametrize("declared, refusal", [
    ({}, "minimum role"),
    ({"public": True, "methods": ["POST"]}, "GET only"),
    ({"public": True, "render": {"inputs": ["luna.node"]}}, "a render"),
    ({"public": True, "forward": True}, "forwarded"),
    ({"public": True, "replicate": True}, "replicated"),
    ({"public": True, "schema": "config"}, "body schema"),
    ({"public": True, "request_example": {"a": 1}}, "request example"),
    ({"public": True, "response": {"description": "bytes"}}, "response"),
    ({"public": True, "errors": {404: "gone"}}, "errors"),
    ({"public": True, "path": "ws/<websocket>"}, "that name"),
    ({"public": True, "query": {"websocket": {"type": "string"}}}, "that name"),
])
def test_a_websocket_asking_for_what_only_a_request_has_is_refused(declared, refusal):
    """
    A socket carries no body, is neither forwarded nor replicated, is not in the published
    document, and is handed over under its own name; guarded, it needs a minimum.
    """
    from trixd.core.plugins import manifest as manifests

    said = _refusal(lambda: manifests.parse({"plugin": "talker", "endpoints": [
        {"path": "ws", "handler": "talk", "websocket": True, **declared}]}))
    assert said is not None, f"{declared} was taken"
    assert refusal in said, said


def test_a_guarded_websocket_with_a_minimum_parses():
    """
    public is an opt-in: a socket may be guarded as any route is.
    """
    from trixd.core.plugins import manifest as manifests

    said = _refusal(lambda: manifests.parse({"plugin": "talker", "endpoints": [
        {"path": "ws", "handler": "talk", "websocket": True, "minimum": "operator"}]}))
    assert said is None, said


@pytest.mark.parametrize("handler, refusal", [
    ("    def talk(self, websocket):\n", "must be async"),
    ("    async def talk(self):\n", "does not take the websocket"),
    ("    async def talk(self, websocket, extra):\n", "needs extra"),
])
def test_a_websocket_handler_the_route_could_not_call_is_refused(rig, tmp_path, handler, refusal):
    """
    A plain function would block the event loop while the socket is open; the other two
    would fail on every connect.
    """
    from trixd.common.errors import PluginRefused
    from trixd.core.plugins import loader

    _talker(tmp_path, f'class Backend:\n    """Unservable."""\n\n{handler}        """Bad."""\n')
    with pytest.raises(PluginRefused, match=refusal):
        loader.load(rig, "talker")


def test_a_backend_whose_close_is_async_is_refused_by_the_load_and_the_check(rig, tmp_path):
    """
    close() is called from a worker thread, so a coroutine would never run: refused
    where the author meets it, not found out on the first unload.
    """
    from trixd.core.plugins import loader
    from trixd.core.plugins.check import check

    path = _talker(tmp_path, TALKER + '\n    async def close(self):\n        """Never run."""\n')
    said = _refusal(lambda: loader.load(rig, "talker"))
    assert said is not None, "a coroutine close() was loaded"
    assert "async" in said, said
    assert any("async" in problem for problem in check(path)), "the check passed it"


def test_a_stop_tells_every_loaded_backend_before_the_listeners_wait(rig, tmp_path):
    """
    A restart is a SIGTERM, and hypercorn then only waits for what is open and cuts it:
    the backend is told first, from a worker thread as on an unload, so its sockets are
    closed by the plugin. Hypercorn is stood in for, and awaits the trigger it is handed.
    """
    import asyncio
    import signal

    from trixd import server
    from trixd.core.plugins import loader

    _talker(tmp_path, TALKER + (
        '\n    def close(self):\n        """Remember being told, and on which thread."""\n'
        '        import threading\n'
        '        self.told = getattr(self, "told", []) + [threading.current_thread().name]\n'))
    backend = loader.load(rig, "talker").backend
    seen = {}

    async def instead_of_hypercorn(application, hypercorn_config, shutdown_trigger=None):
        """
        Serve nothing; ask the process to stop, and stop when the trigger says so.
        """
        if shutdown_trigger is None:
            return
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.wait_for(shutdown_trigger(), 5)
        seen["told_by_then"] = list(getattr(backend, "told", []))

    asyncio.run(server._run(instead_of_hypercorn, rig, object()))

    told = getattr(backend, "told", [])
    assert len(told) == 1, f"the backend was told {len(told)} time(s) at a stop"
    assert told[0] != "MainThread", "close() was called on the event loop's own thread"
    assert seen["told_by_then"] == told, "hypercorn began its stop before the backend was told"


def test_a_swap_and_an_unload_each_tell_the_dropped_backend_once(rig, tmp_path):
    """
    A socket the old backend was handed is not a route, so taking the routes away does not
    end it: the backend is told with close(), and a failing close changes nothing.
    """
    from trixd.core.plugins import loader
    from trixd.core.plugins.registry import current as registry

    _talker(tmp_path)
    loader.load(rig, "talker")
    told = []
    registry().get("talker").backend.close = lambda: told.append("swap")
    loader.load(rig, "talker")
    assert told == ["swap"]

    def stuck():
        told.append("unload")
        raise RuntimeError("stuck")
    registry().get("talker").backend.close = stuck
    loader.unload(rig, "talker")
    assert told == ["swap", "unload"]
    assert registry().get("talker").backend is None, "a failing close stopped the unload"


def test_a_custom_plugin_cannot_take_a_shipped_name(rig):
    """
    A custom copy of services would replace shipped code unseen, so the shipped one wins.
    """
    from trixd.common.settings import current as settings
    from trixd.core.plugins import loader, scaffold

    custom = settings().plugins.custom_directory
    os.makedirs(custom, exist_ok=True)
    scaffold.new("services", custom)
    assert not loader.discover()["services"].startswith(custom)


def test_the_scaffold_command_writes_into_the_custom_directory(rig, tmp_path, capsys):
    """
    What `trixd.server plugin new` writes has to survive the next upgrade.
    """
    from trixd import server
    from trixd.common.settings import current as settings

    config = settings().config_file
    assert server.main(["--config", config, "plugin", "new", "kept"]) == 0
    assert os.path.isfile(os.path.join(settings().plugins.custom_directory, "kept",
                                       "manifest.yaml"))
    assert "[PLUGINS] ENABLED" in capsys.readouterr().out


def test_a_reconcile_with_nothing_to_change_reads_no_file(rig, tmp_path, monkeypatch):
    """
    At a thousand nodes the parse is the whole cost, so an unchanged file under an
    unchanged node is not read again; a node that moved still is, and is repaired.
    """
    from trixd.plugins.prometheus import backend as prometheus

    nodes = {"node001": {"hostname": "node001.cluster", "group": "compute"},
             "node002": {"hostname": "node002.cluster", "group": "compute"}}
    backend = _prometheus_rig(tmp_path, monkeypatch, nodes)
    for name in nodes:
        _hw_file(tmp_path, f"{name}.cluster", "compute")
    read = []
    real = prometheus._read_yaml
    monkeypatch.setattr(prometheus, "_read_yaml", lambda path: read.append(path) or real(path))

    backend.render_rule_files()
    assert len([p for p in read if ".hw." in p]) == 2
    read.clear()
    backend.render_rule_files()
    assert [p for p in read if ".hw." in p] == []

    nodes["node002"]["group"] = "gpu"
    assert backend.render_rule_files()["repaired"] == ["trix.hw.node002.cluster.rules"]
    assert 'luna_group="gpu"' in (tmp_path / "trix.hw.node002.cluster.rules").read_text()


def test_the_luna_plugin_forwards_as_sent_and_luna_decides(rig, client, monkeypatch):
    """
    No token check here: the caller's own header goes to the Luna luna.ini names.
    """
    from types import SimpleNamespace

    seen = {}

    def luna(method, url, **kwargs):
        """
        Luna, answering whatever it was sent.
        """
        seen.update(method=method, url=url, headers=kwargs["headers"])
        return SimpleNamespace(content=b'{"ok": true}', status_code=200,
                               headers={"content-type": "application/json"})

    monkeypatch.setattr("trixd_plugin_luna.backend.requests.request", luna)
    answer = client.get(f"{API_PREFIX}/luna/config/node?a=1&a=2",
                        headers={"x-access-tokens": "a-token-only-luna-judges"})
    assert answer.status_code == 200 and answer.json() == {"ok": True}
    assert seen["url"] == "https://luna.test:7050/config/node?a=1&a=2"
    assert seen["headers"]["x-access-tokens"] == "a-token-only-luna-judges"


def test_unplugging_the_luna_plugin_removes_the_route_to_luna(rig, client, headers):
    """
    The pass-through is a plugin like any other: unplugged, /api/v1/luna is gone.
    """
    assert client.post(f"{API_PREFIX}/system/plugins/luna/disable",
                       headers=headers).status_code == 200
    assert client.get(f"{API_PREFIX}/luna/config/node", headers=headers).status_code == 404
    assert client.post(f"{API_PREFIX}/system/plugins/luna/reload",
                       headers=headers).status_code == 200


def prometheus_module():
    """
    The prometheus backend module, for a test that needs its constants.
    """
    from trixd.plugins.prometheus import backend as prometheus

    return prometheus


def _hw_backend(tmp_path, monkeypatch, reload_ok=True, nodes=None):
    """
    A prometheus backend over tmp_path with one node, Prometheus answering one DIMM, and a
    reload that is counted.

    Luna holds node001, and whatever `nodes` adds, and answers None for every other name,
    as the real client does. A stub that hands a record back for any name asked resolves a
    node Luna has never held to node001's hostname, so a route that asks Luna reads as
    holding that node's rules and the test passes on a record Luna would not have given.
    """
    from types import SimpleNamespace

    from trixd.plugins.prometheus import backend as prometheus

    held = {"node001": {"hostname": "node001.cluster", "group": "compute"}, **(nodes or {})}

    class Luna:
        """
        The nodes Luna holds.
        """

        def node(self, name):
            """
            Its record, or None for a name Luna does not hold.
            """
            return held.get(name)

    def query(url, params=None, **_):
        """
        One component.
        """
        result = [{"metric": {"hostname": "node001.cluster", "luna_group": "compute",
                              "class": "memory", "description": "DIMM", "product": "P",
                              "vendor": "V", "serial": "S1"}}]
        return SimpleNamespace(status_code=200, text="", json=lambda: {"data": {"result": result}})

    reloads = []

    def reload(argv, **kwargs):
        """
        systemctl reload prometheus-server, counted.
        """
        reloads.append(argv)
        return SimpleNamespace(ok=reload_ok, out="", err="" if reload_ok else "unit failed")

    monkeypatch.setattr(prometheus, "luna", lambda: Luna())
    monkeypatch.setattr(prometheus.requests, "get", query)
    monkeypatch.setattr(prometheus.shell, "run", reload)
    monkeypatch.setattr(prometheus, "RELOADS", prometheus.SharedReload())
    backend = prometheus.Backend()
    backend.config(body={"rules_directory": str(tmp_path)})
    return backend, reloads


def test_prometheus_is_asked_over_https_by_default(rig):
    """
    TrinityX serves Prometheus over TLS, so that is the default address.
    """
    from trixd.plugins.prometheus import backend as prometheus

    assert prometheus.DEFAULT_CONFIG["prometheus_url"] == "https://localhost:9090"


def test_a_tls_failure_is_not_answered_by_asking_in_the_clear(rig, tmp_path, monkeypatch):
    """
    Whatever is wrong with the TLS endpoint, plain http is not the answer: the rules are
    not written over a connection nobody chose.
    """
    from types import SimpleNamespace

    import requests

    from trixd.plugins.prometheus import backend as prometheus

    backend, _ = _hw_backend(tmp_path, monkeypatch)
    asked = []

    def plain_only(url, **_):
        """
        A Prometheus without TLS.
        """
        asked.append(url)
        if url.startswith("https://"):
            raise requests.exceptions.SSLError("wrong version number")
        return SimpleNamespace(status_code=200, text="", json=lambda: {"data": {"result": []}})

    monkeypatch.setattr(prometheus.requests, "get", plain_only)
    with pytest.raises(prometheus.BackendFailure):
        backend._query("up")
    assert not [url for url in asked if url.startswith("http://")], asked


def test_a_tls_prometheus_asked_over_http_is_upgraded_and_remembered(rig, tmp_path,
                                                                     monkeypatch):
    """
    http against a TLS Prometheus is retried once on https, and that scheme is kept.
    """
    from types import SimpleNamespace

    from trixd.plugins.prometheus import backend as prometheus

    backend, _ = _hw_backend(tmp_path, monkeypatch)
    backend.config(body={"prometheus_url": "http://localhost:9090"})
    asked = []

    def tls_only(url, **_):
        """
        A TLS Prometheus asked over http, as on a TrinityX controller.
        """
        asked.append(url)
        if url.startswith("http://"):
            return SimpleNamespace(status_code=400,
                                   text="Client sent an HTTP request to an HTTPS server.")
        return SimpleNamespace(status_code=200, text="", json=lambda: {"data": {"result": []}})

    monkeypatch.setattr(prometheus.requests, "get", tls_only)
    backend._query("up")
    assert asked == [asked[0], asked[1]] and asked[1].startswith("https://")
    assert backend.prometheus_url == "https://localhost:9090"


def _trust_store(monkeypatch, cafile="/etc/trixd-test/ca-bundle.pem"):
    """
    A system certificate store at a known path, so a test can say which store was handed
    to requests rather than only that something truthy was. `cafile` of None is a system
    with no store at all.
    """
    import ssl
    from types import SimpleNamespace

    monkeypatch.setattr(ssl, "get_default_verify_paths",
                        lambda: SimpleNamespace(cafile=cafile, capath="/etc/trixd-test/certs"))
    return cafile


def test_a_loopback_that_cannot_verify_is_asked_unverified_from_then_on(rig, tmp_path,
                                                                        monkeypatch):
    """
    The controller certificate carries the box's own names, not localhost, so the first
    query is the one that finds out; the ones after it do not ask again.
    """
    from types import SimpleNamespace

    import requests

    from trixd.plugins.prometheus import backend as prometheus

    backend, _ = _hw_backend(tmp_path, monkeypatch)
    store = _trust_store(monkeypatch)
    asked = []

    def named_for_the_box(url, **kwargs):
        """
        A certificate that does not name the address it is being asked on.
        """
        asked.append(kwargs.get("verify"))
        if kwargs.get("verify"):
            raise requests.exceptions.SSLError("hostname 'localhost' doesn't match")
        return SimpleNamespace(status_code=200, text="", json=lambda: {"data": {"result": []}})

    monkeypatch.setattr(prometheus.requests, "get", named_for_the_box)
    backend._query("up")
    backend._query("up")
    assert asked == [store, False, False], asked


def test_the_loopback_verdict_is_taken_again_after_an_hour(rig, tmp_path, monkeypatch):
    """
    A reissued certificate is verified again without a restart.
    """
    import time
    from types import SimpleNamespace

    from trixd.plugins.prometheus import backend as prometheus

    backend, _ = _hw_backend(tmp_path, monkeypatch)
    store = _trust_store(monkeypatch)
    asked = []

    def answering(url, **kwargs):
        """
        A Prometheus that answers whether or not it is verified.
        """
        asked.append(kwargs.get("verify"))
        return SimpleNamespace(status_code=200, text="", json=lambda: {"data": {"result": []}})

    monkeypatch.setattr(prometheus.requests, "get", answering)
    backend.unverified_from = time.monotonic() - prometheus.UNVERIFIED_FOR - 1
    backend._query("up")
    assert asked == [store], asked


def test_a_prometheus_that_is_not_the_loopback_must_verify(rig, tmp_path, monkeypatch):
    """
    The fallback is for the one address a certificate cannot be expected to carry. Anywhere
    else a certificate that does not verify is the answer, and no second attempt is made.
    """
    from types import SimpleNamespace

    import requests

    from trixd.plugins.prometheus import backend as prometheus

    backend, _ = _hw_backend(tmp_path, monkeypatch)
    backend.config(body={"prometheus_url": "https://prometheus.cluster:9090"})
    store = _trust_store(monkeypatch)
    asked = []

    def never_verifies(url, **kwargs):
        """
        A Prometheus elsewhere whose certificate does not check out.
        """
        asked.append(kwargs.get("verify"))
        raise requests.exceptions.SSLError("certificate verify failed")

    monkeypatch.setattr(prometheus.requests, "get", never_verifies)
    with pytest.raises(prometheus.BackendFailure):
        backend._query("up")
    assert asked == [store], asked


def test_prometheus_is_verified_against_the_system_trust_store(rig, tmp_path, monkeypatch):
    """
    The cluster CA is installed in the operating system's store, so that is what the
    certificate is checked against. The bundle requests reaches for on its own is
    certifi's wherever the daemon runs from a virtual environment, and the cluster CA is
    not in it, which leaves no address verifiable at all.
    """
    from types import SimpleNamespace

    from trixd.plugins.prometheus import backend as prometheus

    backend, _ = _hw_backend(tmp_path, monkeypatch)
    store = _trust_store(monkeypatch)
    asked = []

    def answering(url, **kwargs):
        """
        A Prometheus that answers, whatever it is checked against.
        """
        asked.append(kwargs.get("verify"))
        return SimpleNamespace(status_code=200, text="", json=lambda: {"data": {"result": []}})

    monkeypatch.setattr(prometheus.requests, "get", answering)
    backend._query("up")
    assert asked == [store], asked


def test_a_prometheus_elsewhere_is_refused_when_there_is_no_trust_store(rig, tmp_path,
                                                                       monkeypatch):
    """
    Nothing to check a certificate against is not a reason to stop checking: the query is
    not sent at all, and the refusal says what is missing.
    """
    from types import SimpleNamespace

    from trixd.plugins.prometheus import backend as prometheus

    backend, _ = _hw_backend(tmp_path, monkeypatch)
    backend.config(body={"prometheus_url": "https://prometheus.cluster:9090"})
    _trust_store(monkeypatch, cafile=None)
    asked = []

    def answering(url, **kwargs):
        """
        A Prometheus that would answer, if it were ever asked.
        """
        asked.append(kwargs.get("verify"))
        return SimpleNamespace(status_code=200, text="", json=lambda: {"data": {"result": []}})

    monkeypatch.setattr(prometheus.requests, "get", answering)
    refused = ""
    try:
        backend._query("up")
    except prometheus.BackendFailure as error:
        refused = str(error)
    assert asked == [], asked
    assert "certificate store" in refused, refused


def test_a_loopback_with_no_trust_store_falls_back_like_any_other_failure(rig, tmp_path,
                                                                         monkeypatch):
    """
    The loopback keeps its one probe and its hour whatever stopped the verification, so a
    box whose store has gone missing still has its rules written.
    """
    from types import SimpleNamespace

    from trixd.plugins.prometheus import backend as prometheus

    backend, _ = _hw_backend(tmp_path, monkeypatch)
    _trust_store(monkeypatch, cafile=None)
    asked = []

    def answering(url, **kwargs):
        """
        A Prometheus that answers, whatever it is checked against.
        """
        asked.append(kwargs.get("verify"))
        return SimpleNamespace(status_code=200, text="", json=lambda: {"data": {"result": []}})

    monkeypatch.setattr(prometheus.requests, "get", answering)
    backend._query("up")
    backend._query("up")
    assert asked == [False, False], asked
    assert backend.unverified_from, "the hour is armed, so the next query does not probe again"


def test_a_node_that_rebooted_unchanged_costs_no_write_and_no_reload(rig, tmp_path,
                                                                     monkeypatch):
    """
    The boot-storm case: the node hook asks again after every boot, and nothing changed.
    """
    backend, reloads = _hw_backend(tmp_path, monkeypatch)
    first = backend.import_hw_rules("node001", {"force": False})
    assert first["changed"] is True and len(reloads) == 1
    path = tmp_path / "trix.hw.node001.cluster.rules"
    stamp = path.stat().st_mtime_ns
    for _ in range(50):
        again = backend.import_hw_rules("node001", {"force": False})
        assert again["changed"] is False
    assert len(reloads) == 1, "no reload for an unchanged node"
    assert path.stat().st_mtime_ns == stamp, "the file was not rewritten"


def test_a_changed_rule_file_is_backed_up_before_it_is_overwritten(rig, tmp_path, monkeypatch):
    """
    As Luna does: the old file goes to backup/ with a timestamp, then the new one is written.
    """
    backend, reloads = _hw_backend(tmp_path, monkeypatch)
    backend.import_hw_rules("node001", {})
    answer = backend.set_hw_rules({"nodes": [{"node": "node001", "nhc": False}]})
    assert answer["nodes"][0]["changed"] is True
    kept = list((tmp_path / "backup").glob("trix.hw.node001.cluster.rules.*"))
    assert len(kept) == 1
    assert "nhc: true" in kept[0].read_text(encoding="utf-8")
    assert len(reloads) == 2


def test_a_failed_reload_is_a_502_that_says_so(rig, tmp_path, monkeypatch):
    """
    Luna fails the import when Prometheus does not reload; so does trixd, with the reason.
    """
    from trixd.common.errors import BackendFailure

    backend, _ = _hw_backend(tmp_path, monkeypatch, reload_ok=False)
    with pytest.raises(BackendFailure, match="did not reload: unit failed") as raised:
        backend.import_hw_rules("node001", {})
    assert raised.value.status_code == 502
    with pytest.raises(BackendFailure, match="1 node"):
        backend.set_hw_rules({"nodes": [{"node": "node001", "disabled": True}]})


def _refusal_of(call) -> str:
    """
    What a call was refused with, or an empty string where it was not refused at all.
    """
    from trixd.common.errors import TrixdError

    try:
        call()
    except TrixdError as refusal:
        return refusal.message
    return ""


def test_a_rule_file_promtool_refuses_stays_refused_until_it_is_taken(rig, tmp_path,
                                                                      monkeypatch):
    """
    A file Prometheus's own checker will not take goes on being refused until it is right.

    promtool is asked once per reload, over the files written since the last one. Taken off
    that list before it had answered, a refusal left nothing behind: the next reload for any
    other node handed promtool only its own file and went ahead, Prometheus refused the
    directory it reads and kept its previous configuration, and the node whose file was bad
    was told its rules were in place every time it asked again.
    """
    from trixd.plugins.prometheus import backend as prometheus

    backend, _ = _hw_backend(tmp_path, monkeypatch,
                             nodes={"node002": {"hostname": "node002.cluster",
                                                "group": "compute"}})
    # promtool does not ship everywhere and is not installed here, so this path has never
    # run: without the stub the check is skipped and every reload below is taken.
    tool = tmp_path / "promtool"
    tool.write_text("", encoding="utf-8")
    monkeypatch.setattr(prometheus, "PROMTOOL", (str(tool),))
    bad = str(tmp_path / "trix.hw.node001.cluster.rules")
    refuses, checks, reloads = {bad}, [], []

    def run(argv, **_):
        """
        promtool over the files it is handed, or the reload command.
        """
        if argv[0] == str(tool):
            handed = list(argv[3:])
            checks.append(handed)
            named = sorted(set(handed) & refuses)
            return SimpleNamespace(ok=not named, out="",
                                   err=f"{named}: not a valid rule file" if named else "")
        reloads.append(argv)
        return SimpleNamespace(ok=True, out="", err="")

    monkeypatch.setattr(prometheus.shell, "run", run)

    told = _refusal_of(lambda: backend.import_hw_rules("node001", {}))
    assert checks and bad in checks[0], "promtool was not asked about the file just written"
    assert "promtool refuses" in told, "the refusal did not reach the node that caused it"
    assert not reloads, "Prometheus was reloaded over a file promtool refuses"

    # Any other node's write, which is what used to carry the refusal away with it.
    told = _refusal_of(lambda: backend.import_hw_rules("node002", {}))
    assert bad in checks[-1], (
        "another node's reload was checked over its own file alone, so the refused one was "
        "never named again while Prometheus went on refusing the directory it reads")
    assert "promtool refuses" in told and not reloads

    # The node's own retry. Nothing has changed on disk, so nothing is written - but the
    # check it is waiting on has still never passed, and it has to be told so.
    told = _refusal_of(lambda: backend.import_hw_rules("node001", {}))
    assert "promtool refuses" in told, (
        "asked again over a file promtool refuses, the node was answered that its rules "
        "are in place, with no reload attempted and nothing left saying otherwise")
    assert not reloads

    # Put right: the reload is taken, and what it covered stops being owed one.
    refuses.clear()
    assert backend.import_hw_rules("node001", {})["changed"] is False
    assert len(reloads) == 1, "the reload was never sent once promtool took the file"
    backend.import_hw_rules("node002", {})
    assert len(reloads) == 1, "a file promtool has taken is still being treated as pending"


def test_a_reload_that_failed_is_still_owed_when_the_writer_asks_again(rig, tmp_path,
                                                                      monkeypatch):
    """
    A write whose reload never landed is told so again, not that its rules are in place.

    promtool refusing and the reload command failing leave Prometheus in the same state -
    serving the configuration it held before the write - and what is owed a reload was put
    back for the first and dropped for the second. So the node that wrote took its 502,
    asked again, found its file unchanged and nothing outstanding, and was answered that
    its rules were in place while Prometheus had never read them.
    """
    from trixd.common.errors import BackendFailure

    backend, reloads = _hw_backend(tmp_path, monkeypatch, reload_ok=False)
    with pytest.raises(BackendFailure):
        backend.import_hw_rules("node001", {})
    path = tmp_path / "trix.hw.node001.cluster.rules"
    assert path.is_file() and len(reloads) == 1, (
        "nothing was written, or no reload was attempted over it, so there is no reload "
        "outstanding for the retry below to be told about")
    stamp = path.stat().st_mtime_ns

    try:
        again = backend.import_hw_rules("node001", {})
    except BackendFailure as refusal:
        again = refusal

    assert isinstance(again, BackendFailure), (
        f"asked again after a reload that failed, the node was answered {again} while "
        "Prometheus is still on the configuration it held before the write")
    assert path.stat().st_mtime_ns == stamp, (
        "the retry rewrote the file, so this says nothing about the write that finds "
        "nothing to do and is answered from the record alone")
    assert len(reloads) == 2, "the reload Prometheus never took was not attempted again"


def test_a_regenerate_leaves_one_live_rule_file_and_not_two(rig, tmp_path, monkeypatch):
    """
    Force writes the name Luna resolves now, and the file it found stops being loaded.

    Prometheus reads a glob, not a list of names, so a file left behind under the name a
    node answered to before is still loaded: both fire, and the one left behind goes on
    selecting the group the node has left. Retired rather than deleted, as every other
    route here retires a file it takes out of service.
    """
    import glob

    backend, _ = _hw_backend(tmp_path, monkeypatch)
    # What a node's file is called when it was written before the hostname Luna holds for
    # it now, carrying a group it has since left.
    was = str(_hw_file(tmp_path, "node001", "stale"))
    assert backend._host_of("node001") == "node001.cluster", (
        "Luna resolves node001 to the name the planted file already carries, so a "
        "regenerate would write that same file and this would prove nothing")

    answer = backend.import_hw_rules("node001", {"force": True})

    assert answer["hostname"] == "node001.cluster"
    live = sorted(os.path.basename(found) for found in
                  glob.glob(os.path.join(str(tmp_path), "trix.hw.*.rules")))
    assert live == ["trix.hw.node001.cluster.rules"], (
        f"Prometheus loads this glob and it holds more than this node's one file: {live}")
    selecting = [name for name in live if 'luna_group="stale"' in
                 (tmp_path / name).read_text(encoding="utf-8")]
    assert not selecting, (
        f"a loaded rule file still selects the group the node has left: {selecting}")
    assert not os.path.isfile(was), "the file it found is still in the glob Prometheus reads"
    assert len(list((tmp_path / "backup").glob("trix.hw.node001.rules.*"))) == 1, (
        "the file it found was lost rather than retired")


def test_a_regenerate_writes_the_name_luna_resolves_even_when_the_rules_are_identical(
        rig, tmp_path, monkeypatch):
    """
    Identical content is not a reason to leave a node's rules under the old name.

    This is the ordinary case rather than a corner: a regenerate reads the same hardware and
    produces the same document byte for byte, and what has changed is only the name the file
    carries. Compared on the documents alone, force then reports the rules in order and
    writes nothing, so the node keeps answering under a name Luna no longer resolves and
    nothing moves it - which is also what would leave the file above unretired.
    """
    import shutil

    backend, _ = _hw_backend(tmp_path, monkeypatch)
    backend.import_hw_rules("node001", {})
    target = tmp_path / "trix.hw.node001.cluster.rules"
    was = tmp_path / "trix.hw.node001.rules"
    # The document a regenerate produces, under the name the node answered to before: the
    # comparison has to look past content that is equal and a name that is not.
    shutil.move(str(target), str(was))

    answer = backend.import_hw_rules("node001", {"force": True})

    assert target.is_file(), (
        "force compared the documents alone and left this node's rules under a name Luna "
        "no longer resolves, with nothing written and nothing moved")
    assert answer["changed"] is True and answer["hostname"] == "node001.cluster"


def test_a_regenerate_whose_rules_are_identical_still_retires_the_duplicate(
        rig, tmp_path, monkeypatch):
    """
    Identical content is not a reason to leave a second file of this node's loaded.

    The unchanged answer is reached by the clause that says the hostname file exists, and a
    second file is found only when that one exists too - so both hold at once. A force that
    read back its own document returned saying the rules were in order, and the duplicate
    it was meant to take out of the glob stayed in it, selecting the group the node has
    left, for as long as nothing else rewrote the node.
    """
    import glob
    import shutil

    backend, _ = _hw_backend(tmp_path, monkeypatch)
    backend.import_hw_rules("node001", {})
    live = tmp_path / "trix.hw.node001.cluster.rules"
    was = tmp_path / "trix.hw.node001.rules"
    # Both names on disk with the same document: the one Luna resolves now, and the one the
    # node answered to before a rename. A regenerate reads the same hardware and produces
    # what is already in both of them, which is the ordinary case rather than a corner.
    shutil.copy2(str(live), str(was))
    assert was.read_text(encoding="utf-8") == live.read_text(encoding="utf-8"), (
        "the two files are not on disk with the same content, so neither the unchanged "
        "answer nor the retire that has to happen anyway is reached")

    answer = backend.import_hw_rules("node001", {"force": True})

    loaded = sorted(os.path.basename(found) for found in
                    glob.glob(os.path.join(str(tmp_path), "trix.hw.*.rules")))
    assert loaded == ["trix.hw.node001.cluster.rules"], (
        f"Prometheus loads this glob and it still holds a duplicate of this node: {loaded}")
    assert len(list((tmp_path / "backup").glob("trix.hw.node001.rules.*"))) == 1, (
        "the duplicate was lost rather than retired")
    assert answer["changed"] is True, (
        "a file was taken out of the glob Prometheus loads, so something did change")


def test_callers_waiting_together_share_a_reload_and_none_gets_an_earlier_one(rig):
    """
    The two halves of the contract, driven rather than timed.

    A reload covers the tickets taken before it started, so one caller that arrives first
    gets its own and everyone who asks while it runs shares the next - thirty callers, two
    reloads, and not one of the twenty-nine answered by the reload that was already running
    when they asked, because their files were not on disk yet.

    The overlap is arranged with an event instead of a sleep. Asserting a count of reloads
    after starting thirty threads and hoping they overlap tests how the machine scheduled
    them: on a loaded box they run one after another, each gets its own reload, and the
    test fails having found nothing wrong.
    """
    import threading

    from trixd.plugins.prometheus.backend import SharedReload

    shared = SharedReload()
    gate = threading.Event()
    running = threading.Event()
    names = []

    def held_reload():
        """
        A reload that does not finish until the test lets it, and says which run it was.
        """
        names.append(f"run-{len(names) + 1}")
        running.set()
        gate.wait(30)
        return True, names[-1]

    answers = {}

    def caller(number):
        """
        One writer asking for a reload after its own write.
        """
        answers[number] = shared.run(held_reload)

    first = threading.Thread(target=caller, args=(0,))
    first.start()
    assert running.wait(30), "the first caller never reached the reload, so nothing overlaps"

    rest = [threading.Thread(target=caller, args=(number,)) for number in range(1, 30)]
    for thread in rest:
        thread.start()
    waiting = _until(lambda: _issued(shared) == 30)
    assert waiting, f"only {_issued(shared)} of 30 callers had taken a ticket"

    gate.set()
    first.join(30)
    for thread in rest:
        thread.join(30)

    assert len(answers) == 30 and all(ok for ok, _ in answers.values()), answers
    assert shared.runs == 2, f"{shared.runs} reloads where the first covers only itself"
    assert answers[0][1] == "run-1", answers[0]
    served = {number: outcome for number, outcome in answers.items() if number}
    assert all(said == "run-2" for _, said in served.values()), (
        "somebody was answered by the reload that was already running when they asked: "
        f"{sorted(set(said for _, said in served.values()))}")


def _issued(shared) -> int:
    """
    How many tickets have been taken, read under the lock the counter lives behind.
    """
    with shared.condition:
        return shared.issued


def _until(settled, seconds: float = 30.0) -> bool:
    """
    Whether something became true inside the deadline, polled rather than slept through.
    """
    import time

    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if settled():
            return True
        time.sleep(0.01)
    return settled()


def test_the_hardware_rules_of_every_node_can_be_listed(rig, tmp_path, monkeypatch):
    """
    Luna's export as a route: all nodes, some by name, counts only, and a missing one named.
    """
    from types import SimpleNamespace

    backend, _ = _hw_backend(tmp_path, monkeypatch)
    backend.import_hw_rules("node001", {})
    every = backend.list_hw_rules(SimpleNamespace(query_params={}))["nodes"]
    assert every[0]["node"] == "node001.cluster" and every[0]["exists"] is True
    assert every[0]["rules"] == 1 and "document" in every[0]
    some = backend.list_hw_rules(SimpleNamespace(
        query_params={"nodes": "node001,node999", "detail": "no"}))["nodes"]
    assert some[0]["exists"] is True and "document" not in some[0]
    assert some[1] == {"node": "node999", "exists": False}


def test_a_renamed_node_carries_its_rule_files_and_needs_the_old_name(rig, tmp_path, monkeypatch):
    """
    Luna has already renamed the node, so only the caller still knows what the files were
    written under. Without it there is nothing to find them by, and a file left behind
    stops matching anything without ever being noticed.
    """
    from trixd.common.errors import BadRequest

    backend, _ = _hw_backend(tmp_path, monkeypatch)
    backend.import_hw_rules("node001", {})
    before = sorted(os.listdir(backend._rules_dir()))
    assert any("node001" in name for name in before)

    with pytest.raises(BadRequest, match="was names what the node was called"):
        backend.rename_hw_rules("node001", {})
    with pytest.raises(BadRequest):
        backend.rename_hw_rules("node001", {"was": "   "})
    assert sorted(os.listdir(backend._rules_dir())) == before, "a refusal moved nothing"


def test_a_node_that_is_gone_has_its_rule_files_retired_not_deleted(rig, tmp_path, monkeypatch):
    """
    Retired means out of the glob Prometheus loads, under backup/, and still readable: a
    file retired by mistake can be put back. Deleting it could not be undone.
    """
    backend, reloads = _hw_backend(tmp_path, monkeypatch)
    backend.import_hw_rules("node001", {})
    rules = backend._rules_dir()
    before = len(reloads)
    live = [name for name in os.listdir(rules) if name.endswith(".rules")]
    assert live, "nothing was written, so retiring it proves nothing"

    answer = backend.remove_hw_rules("node001")
    assert answer["retired"], "nothing was reported as retired"
    assert [name for name in os.listdir(rules) if name.endswith(".rules")] == []
    kept = os.listdir(os.path.join(rules, "backup"))
    assert kept, "retired, but not kept where it can be put back"
    assert len(reloads) > before, "Prometheus was not told the rules changed"


def _factory_file(tmp_path, body=None):
    """
    The baseline the installer renders, as a file on disk.
    """
    import yaml
    path = tmp_path / "exporters.yaml"
    path.write_text(yaml.safe_dump(body if body is not None else {
        "nodes": {"node": {"port": 14200}, "lshw": {"port": 14208, "interval": "5m"}},
        "controllers": {"node": {"port": 14200}, "ha": {"port": 14205}},
    }), encoding="utf-8")
    return str(path)


def test_an_empty_table_renders_what_the_factory_file_says(rig, tmp_path):
    """
    The upgrade case, and the reason the baseline is a file rather than rows: a cluster that has
    changed nothing has no rows at all, and must render exactly what it rendered yesterday.
    """
    from trixd.plugins.prometheus import exporters

    baseline = exporters.factory(_factory_file(tmp_path))

    resolved = exporters.for_node("node001", "compute", baseline, {}, {})
    assert sorted(resolved) == ["lshw", "node"]
    assert resolved["lshw"] == {"port": 14208, "interval": "5m"}


def test_a_group_overrides_the_cluster_and_a_node_overrides_its_group(rig, tmp_path):
    """
    The ladder, in one go: least specific first, each one having the last word over the one
    before it.
    """
    from trixd.plugins.prometheus import exporters

    baseline = exporters.factory(_factory_file(tmp_path))
    rows = {"cluster": {"node": {"interval": "30s"}},
            "group:gpu": {"node": {"interval": "15s"}},
            "node:node002": {"node": {"interval": "5s"}}}

    assert exporters.for_node("node001", "compute", baseline, {}, rows)["node"]["interval"] == "30s"
    assert exporters.for_node("node001", "gpu", baseline, {}, rows)["node"]["interval"] == "15s"
    assert exporters.for_node("node002", "gpu", baseline, {}, rows)["node"]["interval"] == "5s"


def test_a_scope_switches_one_off_and_declares_one_the_factory_never_heard_of(rig, tmp_path):
    """
    A deviation is not only on or off: it carries a port, so a site can add its own exporter, and
    absence has to mean inherit or nothing could ever be turned off.
    """
    from trixd.plugins.prometheus import exporters

    baseline = exporters.factory(_factory_file(tmp_path))
    rows = {"group:gpu": {"lshw": False, "storcli": {"port": 14211}}}

    resolved = exporters.for_node("node001", "gpu", baseline, {}, rows)

    assert "lshw" not in resolved, "a scope could not switch a factory exporter off"
    assert resolved["storcli"] == {"port": 14211}, "a scope could not declare its own exporter"
    assert "lshw" in exporters.for_node("node001", "compute", baseline, {}, rows), \
        "switching it off for one group took it from another"


def test_a_deviation_written_as_nothing_switches_the_exporter_off(rig, tmp_path):
    """
    `lshw:` with nothing under it is off, exactly as `false` is.

    yaml reads a key with nothing under it as null, and a scope stored as JSON carries a
    null the same way, so this is what an operator who clears a value leaves behind. Read
    instead as a value this does not understand, it warns and keeps the exporter as the
    baseline has it - on, in the one place somebody had just switched it off.
    """
    from trixd.plugins.prometheus import exporters

    baseline = exporters.factory(_factory_file(tmp_path))
    rows = {"group:gpu": {"lshw": None}}

    resolved = exporters.for_node("node001", "gpu", baseline, {}, rows)

    assert "lshw" not in resolved, "a deviation of null left the exporter on"
    assert "lshw" in exporters.for_node("node001", "compute", baseline, {}, rows), \
        "switching it off for one group took it from another"


def test_a_more_specific_scope_switches_an_exporter_back_on_as_it_was(rig, tmp_path):
    """
    Off for a group and on for one node of it: `true` is on as it comes, so the node has the
    exporter back with the baseline's fields, and a mapping changes those and keeps the rest.
    """
    from trixd.plugins.prometheus import exporters

    baseline = exporters.factory(_factory_file(tmp_path))
    rows = {"group:gpu": {"lshw": False},
            "node:node001": {"lshw": True},
            "node:node002": {"lshw": {"port": 24208}}}

    back = exporters.for_node("node001", "gpu", baseline, {}, rows)
    moved = exporters.for_node("node002", "gpu", baseline, {}, rows)

    assert back.get("lshw") == {"port": 14208, "interval": "5m"}, back
    assert moved.get("lshw") == {"port": 24208, "interval": "5m"}, moved
    assert "lshw" not in exporters.for_node("node003", "gpu", baseline, {}, rows), \
        "switching it back on for one node took the group's off from another"


def test_a_definition_moves_a_port_everywhere_without_touching_the_file(rig, tmp_path):
    """
    A site that runs an exporter on another port says so once, rather than per group.
    """
    from trixd.plugins.prometheus import exporters

    baseline = exporters.factory(_factory_file(tmp_path))

    resolved = exporters.for_node("node001", "compute", baseline, {"node": {"port": 24200}}, {})

    assert resolved["node"]["port"] == 24200


def test_a_definition_stays_on_the_ladder_the_exporter_is_on(rig, tmp_path):
    """
    A definition changes an exporter where the baseline has it and nowhere else, so moving
    the port of a nodes' exporter does not start scraping it on every controller, nor the
    other way round. One defined from nothing is the nodes', until a controller scope names it.
    """
    from trixd.plugins.prometheus import exporters

    baseline = exporters.factory(_factory_file(tmp_path))
    defined = {"qaexp": {"port": 9500, "interval": "1m"}, "lshw": {"port": 24208},
               "ha": {"port": 24205}}

    node = exporters.for_node("node001", "compute", baseline, defined, {})
    controller = exporters.for_controller("ctrl1.cluster", baseline, defined, {})

    assert node["qaexp"] == {"port": 9500, "interval": "1m"}, node
    assert node["lshw"] == {"port": 24208, "interval": "5m"}, node
    assert controller["ha"] == {"port": 24205}, controller
    assert "qaexp" not in controller and "lshw" not in controller, \
        f"a definition put a nodes' exporter on a controller: {sorted(controller)}"
    assert "ha" not in node, f"a definition put a controllers' exporter on a node: {sorted(node)}"

    rows = {"controllers": {"qaexp": True}, "ctrl2.cluster": {"qaexp": {"interval": "5m"}}}
    one = exporters.for_controller("ctrl1.cluster", baseline, defined, rows)
    two = exporters.for_controller("ctrl2.cluster", baseline, defined, rows)
    assert one.get("qaexp") == {"port": 9500, "interval": "1m"}, one
    assert two.get("qaexp") == {"port": 9500, "interval": "5m"}, two


def test_a_controller_resolves_on_its_own_ladder_and_not_the_nodes(rig, tmp_path):
    """
    The two ladders are separate on purpose: a rule written for every node must not land on a
    controller, which is not one of Luna's nodes.

    The cluster scope moves an interval on `node`, the one exporter both baselines carry, because
    a deviation on a name the controllers baseline lacks is a no-op there by construction - it
    could leak for years and this would still pass. A node is resolved from the same rows as
    well, so the row is known to do something on the ladder it was written for.
    """
    from trixd.plugins.prometheus import exporters

    baseline = exporters.factory(_factory_file(tmp_path))
    rows = {"cluster": {"node": {"interval": "9m"}},
            "controllers": {"ha": {"interval": "1m"}},
            "ctrl2.cluster": {"ha": False}}

    one = exporters.for_controller("ctrl1.cluster", baseline, {}, rows)
    two = exporters.for_controller("ctrl2.cluster", baseline, {}, rows)
    on_a_node = exporters.for_node("node001", "compute", baseline, {}, rows)

    assert one["ha"]["interval"] == "1m", "the controllers scope did not apply"
    assert "ha" not in two, "a controller's own row did not override the controllers scope"
    assert "node" in one and "node" in two, "the controllers baseline lost its own node exporter"
    assert on_a_node["node"]["interval"] == "9m", \
        "the cluster scope did not reach a node, so a leak onto a controller would not show here"
    for hostname, resolved in (("ctrl1.cluster", one), ("ctrl2.cluster", two)):
        assert resolved["node"].get("interval") is None, \
            f"the cluster scope leaked onto {hostname}: its node exporter carries the interval " \
            f"{resolved['node'].get('interval')!r} that was written for every node"
        assert "lshw" not in resolved, \
            f"an exporter from the nodes baseline was scraped on {hostname}"


def test_a_rule_written_for_every_controller_does_not_reach_a_node(rig, tmp_path):
    """
    The same separation in the other direction: the controllers scope and a controller's own row
    are read on the controller ladder alone, so neither reaches one of Luna's nodes.

    Both rows move a timeout on `node`, the one exporter both baselines carry - a name the nodes
    baseline lacks would arrive on a node without a port and be dropped by the render, so it
    would leak in silence. The controller's own row is keyed on a bare hostname, which is how a
    controller writes its scope, and it is given the node's own name so that a ladder reading the
    wrong row has somewhere to land.
    """
    from trixd.plugins.prometheus import exporters

    baseline = exporters.factory(_factory_file(tmp_path))
    rows = {"controllers": {"node": {"timeout": "11s"}},
            "node001": {"node": {"timeout": "12s"}}}

    assert exporters.for_controller("node001", baseline, {}, rows)["node"]["timeout"] == "12s", \
        "neither controller row applied, so a leak onto a node would not show here"

    resolved = exporters.for_node("node001", "compute", baseline, {}, rows)

    assert resolved["node"].get("timeout") is None, \
        "a rule written for a controller reached a node: its node exporter carries the " \
        f"timeout {resolved['node'].get('timeout')!r}"


def test_the_factory_file_is_read_again_only_when_it_moves(rig, tmp_path, monkeypatch):
    """
    A render asks for the baseline on every pass, and a pass can follow every node change. The
    file is parsed when it changes and not once per boot in a boot storm.
    """
    import yaml
    from trixd.plugins.prometheus import exporters

    path = _factory_file(tmp_path)
    reads = []
    original = yaml.safe_load
    monkeypatch.setattr(yaml, "safe_load", lambda *a, **k: reads.append(1) or original(*a, **k))

    exporters.factory(path)
    exporters.factory(path)
    exporters.factory(path)
    assert len(reads) == 1, f"the file was parsed {len(reads)} times for three asks"

    os.utime(path, (0, 0))
    exporters.factory(path)
    assert len(reads) == 2, "a changed file was not read again"


def test_a_broken_factory_file_keeps_what_was_loaded(rig, tmp_path):
    """
    A half-written or invalid file must not empty Prometheus's target list. It is said loudly and
    the daemon renders what it already had.
    """
    from trixd.plugins.prometheus import exporters

    path = _factory_file(tmp_path)
    good = exporters.factory(path)
    assert good.get("nodes")

    with open(path, "w", encoding="utf-8") as handle:
        handle.write("nodes: {node: {port: 14200}\n")      # never closed
    os.utime(path, (1, 1))

    assert exporters.factory(path).get("nodes"), "a broken file emptied the baseline"


def test_the_render_scrapes_what_the_factory_file_says_and_the_controllers_it_names(
        rig, tmp_path, monkeypatch):
    """
    The whole point of the file: the ten the product installs rather than the five that were
    typed into the daemon, and the controllers as targets in their own right.

    The labels are asserted, not just the count, because dashboards and alert rules group by
    them - they are what a customer sees, and they must match what the file_sd this replaces
    emitted: exporter, luna_group, hostname.
    """
    backend = _prometheus_rig(tmp_path, monkeypatch,
                              {"node001": {"hostname": "node001.cluster", "group": "compute"}})
    path = _factory_file(tmp_path, {
        "nodes": {"node": {"port": 14200}, "amd": {"port": 14209}},
        "controllers": {"node": {"port": 14200}, "ha": {"port": 14205}},
        "hosts": {"ctrl1.cluster": {"address": "10.141.255.252"}},
    })
    backend.config({"exporters_file": path})

    rendered = backend.render_targets()
    by_target = {entry["targets"][0]: entry["labels"] for entry in rendered}

    assert "10.141.255.252:14205" in by_target, "the controller is not scraped for ha"
    assert by_target["10.141.255.252:14205"] == {
        "exporter": "ha", "luna_group": "controller", "hostname": "ctrl1.cluster"}, \
        "a controller's labels no longer match what file_sd emitted"
    assert by_target["node001.cluster:14209"]["exporter"] == "amd", \
        "an exporter the product installs but the daemon never listed is still not scraped"
    assert by_target["node001.cluster:14209"]["luna_group"] == "compute"


def test_a_deviation_changes_what_one_group_is_scraped_on(rig, tmp_path, monkeypatch):
    """
    End to end through the render: a site turns one exporter off for a group and moves another's
    port, and only that group moves.
    """
    from trixd.utils import declarations

    backend = _prometheus_rig(tmp_path, monkeypatch, {
        "node001": {"hostname": "node001.cluster", "group": "compute"},
        "node002": {"hostname": "node002.cluster", "group": "gpu"}})
    backend.config({"exporters_file": _factory_file(tmp_path, {
        "nodes": {"node": {"port": 14200}, "lshw": {"port": 14208}}})})
    declarations.write("prometheus", "exporter-scope", "group:gpu",
                       {"lshw": False, "node": {"port": 24200}})

    by_host = {}
    for entry in backend.render_targets():
        by_host.setdefault(entry["labels"]["hostname"], []).append(entry["targets"][0])

    assert sorted(by_host["node001.cluster"]) == ["node001.cluster:14200",
                                                  "node001.cluster:14208"]
    assert by_host["node002.cluster"] == ["node002.cluster:24200"], \
        "the gpu group did not get its own port, or kept the exporter it switched off"


def _scrape_addresses(backend) -> list:
    """
    The distinct addresses the service discovery document scrapes this cluster on.

    A node is rendered once per exporter, so the count is checked here: "every target" is
    the claim each caller below makes, and a document holding one target would satisfy it
    by accident.
    """
    rendered = backend.render_targets()
    assert len(rendered) > 1, \
        f"one target says nothing about every target: {rendered}"
    return sorted({entry["targets"][0].rsplit(":", 1)[0] for entry in rendered})


def test_a_node_with_a_bmc_is_scraped_on_the_interface_it_provisions_over(rig, tmp_path,
                                                                          monkeypatch):
    """
    A node holds an address on every network it is on, and the exporters answer on one of
    them. Published on its BMC address a node is scraped on a board that runs no exporter,
    and every series it has stops.

    Both halves are asserted: that the provisioning address is published, and that the
    other interface's address is published nowhere. Only the second fails on a render that
    emits both, which reads as a working cluster with every node counted twice.
    """
    backend = _prometheus_rig(tmp_path, monkeypatch, {"node001": {
        "hostname": "node001.cluster", "group": "compute", "provision_interface": "BOOTIF",
        "interfaces": [{"interface": "BOOTIF", "ipaddress": "10.141.0.1",
                        "network": "cluster"},
                       {"interface": "BMC", "ipaddress": "10.148.0.1",
                        "network": "ipmi"}]}})

    assert _scrape_addresses(backend) == ["10.141.0.1"], \
        "a target names an address the node does not provision over, so the BMC is being " \
        "scraped as though it answered for the node"


def test_the_scrape_address_follows_provision_interface_and_not_the_name_bootif(rig, tmp_path,
                                                                                monkeypatch):
    """
    Which interface a node provisions over is a field Luna holds, and BOOTIF is what that
    field usually says rather than what it means. A selector carrying the name instead
    agrees with the field on every cluster that has not moved it, so the two are only ever
    told apart by a node that provisions over something else.

    The record is the one above with that field moved and nothing else changed, so the
    field is the only thing that can account for the address.
    """
    backend = _prometheus_rig(tmp_path, monkeypatch, {"node001": {
        "hostname": "node001.cluster", "group": "compute", "provision_interface": "BMC",
        "interfaces": [{"interface": "BOOTIF", "ipaddress": "10.141.0.1",
                        "network": "cluster"},
                       {"interface": "BMC", "ipaddress": "10.148.0.1",
                        "network": "ipmi"}]}})

    assert _scrape_addresses(backend) == ["10.148.0.1"], \
        "the address came from somewhere other than the interface provision_interface names"


def test_a_provision_interface_the_node_has_no_interface_for_falls_back_to_the_hostname(
        rig, tmp_path, monkeypatch):
    """
    The field and the interface rows are separate tables at Luna and nothing reconciles
    them, so a node can name an interface it no longer holds - renamed, or removed with the
    field left behind. The render still has to publish a target for it.

    What it publishes is the hostname, which is what Prometheus resolved before any address
    selection existed. An addressed interface the node does hold must not stand in for the
    one named: taking the only interface there is would be right on most nodes and wrong on
    this one, where it is the BMC.
    """
    backend = _prometheus_rig(tmp_path, monkeypatch, {"node001": {
        "hostname": "node001.cluster", "group": "compute", "provision_interface": "BOOTIF",
        "interfaces": [{"interface": "BMC", "ipaddress": "10.148.0.1",
                        "network": "ipmi"}]}})

    assert _scrape_addresses(backend) == ["node001.cluster"], \
        "an interface the node holds was published although provision_interface names another"


def test_a_provisioning_interface_with_no_address_publishes_the_hostname(rig, tmp_path,
                                                                         monkeypatch):
    """
    Luna carries an interface and its address in two tables, so an interface held with no
    address at all is an ordinary state rather than a broken record.

    Read by subscript that one node would take the whole document down: http_sd is answered
    nothing and every node on the cluster leaves the scrape pool. What is published instead
    is the hostname, never a target with nothing in front of its port.
    """
    backend = _prometheus_rig(tmp_path, monkeypatch, {"node001": {
        "hostname": "node001.cluster", "group": "compute", "provision_interface": "BOOTIF",
        "interfaces": [{"interface": "BOOTIF", "network": "cluster",
                        "macaddress": "aa:bb:cc:dd:ee:01"}]}})

    assert _scrape_addresses(backend) == ["node001.cluster"], \
        "an interface with no address did not fall back to the hostname"


def test_a_provisioning_address_that_does_not_parse_publishes_the_hostname(rig, tmp_path,
                                                                           monkeypatch):
    """
    The case above is an interface Luna hands over with no address field. This is the same
    cluster state reached by the other route Luna takes for it - an interface on a network
    with DHCP on, nodes kept out of the pool and nothing assigned - where Luna substitutes a
    placeholder into the field instead of leaving it out. The two have to publish the same
    thing, and only the first one did: a placeholder is truthy, so it was published as the
    scrape address under the node's own hostname and group labels. That reads as a healthy
    node and names a host no resolver will answer, and every node in that state collapses
    onto one instance label, which is the value a series is told apart by.

    The rule is that the address has to parse, so the first value asserted is not the
    placeholder's text: a check matching that one string would pass whatever Luna substituted
    next, across a repository boundary that would say nothing when it moved. The address that
    does parse is asserted too, because a selection answering nothing at all would satisfy
    the other two.
    """
    for held, published in (("10.141.0.1", "10.141.0.1"),
                            ("not an address", "node001.cluster"),
                            ("!!Invalid!!", "node001.cluster")):
        backend = _prometheus_rig(tmp_path, monkeypatch, {"node001": {
            "hostname": "node001.cluster", "group": "compute",
            "provision_interface": "BOOTIF",
            "interfaces": [{"interface": "BOOTIF", "ipaddress": held, "network": "cluster",
                            "macaddress": "aa:bb:cc:dd:ee:01"}]}})

        assert _scrape_addresses(backend) == [published], \
            f"an interface holding {held!r} is not scraped on {published}"


def test_only_a_v6_scrape_address_is_bracketed_in_front_of_its_port(rig, tmp_path,
                                                                    monkeypatch):
    """
    A v6 address carries colons of its own, so put in front of a port it reads as one run of
    colons with no boundary. Prometheus takes the document, admits the target and reports
    `too many colons in address` against that target alone - so the series is never
    collected while the document it arrived in stays valid, and nothing outside that one
    target's own error says so.

    The exporter file's `hosts` is where such an address arrives: what a site writes there is
    carried through as it stands, unlike a node's, which Luna keeps in a column this render
    does not read.

    Asserted on the whole target string, the port included. Taking the port off first leaves
    a v6 address looking unharmed whether it was bracketed or not, which is how a check here
    reads as proof while passing without the fix. The v4 and hostname cases are asserted
    beside it, and the node's v4 address on every pass, because bracketing everything would
    satisfy the v6 case on its own.
    """
    for case, (held, published) in enumerate((("2001:db8::1", "[2001:db8::1]:14200"),
                                              ("10.141.255.252", "10.141.255.252:14200"),
                                              ("controller1.cluster",
                                               "controller1.cluster:14200"))):
        room = tmp_path / f"case{case}"
        room.mkdir()
        backend = _prometheus_rig(tmp_path, monkeypatch, {"node001": {
            "hostname": "node001.cluster", "group": "compute",
            "provision_interface": "BOOTIF",
            "interfaces": [{"interface": "BOOTIF", "ipaddress": "10.141.0.1",
                            "network": "cluster"}]}})
        backend.config(body={"exporters_file": _factory_file(room, {
            "nodes": {"node": {"port": 14200}},
            "controllers": {"node": {"port": 14200}},
            "hosts": {"controller1.cluster": {"address": held}}})})

        by_host = {}
        for entry in backend.render_targets():
            by_host.setdefault(entry["labels"]["hostname"], []).append(entry["targets"][0])

        assert by_host.get("controller1.cluster") == [published], \
            f"a controller held at {held!r} is not scraped on {published}"
        assert by_host.get("node001.cluster") == ["10.141.0.1:14200"], \
            "a v4 address did not come through the same pass unchanged"


def test_an_over_long_scope_is_refused_rather_than_failing_in_the_database(rig, tmp_path,
                                                                           monkeypatch):
    """
    A path segment reaches the declaration's name column, which holds 255 characters. Without
    this the caller's mistake arrives as a 500 from the database rather than as a refusal.
    """
    import pytest
    from trixd.common.errors import BadRequest

    backend = _prometheus_rig(tmp_path, monkeypatch, {})

    with pytest.raises(BadRequest):
        backend.set_applied("group:" + "x" * 300, {"exporters": {"node": True}})


def _bound(endpoint_path, verb, handler_name, tmp_path, monkeypatch, nodes=None):
    """
    One of this plugin's endpoints as the daemon binds it: the manifest's own schema turned
    into the pydantic model FastAPI would use, in front of the real handler.

    Calling the backend directly - as every other test here does - skips exactly the layer
    where a schema and a handler can disagree while the suite stays green.
    """
    import yaml
    from trixd.core.plugins import binder, manifest as manifests

    here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    document = yaml.safe_load(open(os.path.join(here, "trixd/plugins/prometheus/manifest.yaml"),
                                   encoding="utf-8"))
    parsed = manifests.parse(document)
    endpoint = [e for e in parsed.endpoints
                if e.path == endpoint_path and verb in [m.upper() for m in e.methods]][0]
    models = manifests.build_models(parsed)
    backend = _prometheus_rig(tmp_path, monkeypatch, nodes or {})
    model = models.get(endpoint.body_schema) if endpoint.body_schema else None
    operation = binder._endpoint_function(getattr(backend, handler_name), endpoint, model,
                                          "prometheus", verb)
    import inspect
    operation.body_model = inspect.signature(operation).parameters["body"].annotation
    return operation, [e for e in document["endpoints"]
                       if e["path"] == endpoint_path and verb in e["methods"]][0]


def test_the_scope_endpoint_takes_the_body_its_own_manifest_documents(rig, tmp_path,
                                                                      monkeypatch):
    """
    The documented request example, through the model the manifest declares. A schema asking
    for one shape while the handler reads another answers 422 to the only body anybody would
    send, and no test that calls the backend directly can see it.
    """
    operation, documented = _bound("exporters/applied/<where>", "PATCH", "set_applied",
                                   tmp_path, monkeypatch)

    answer = operation(where="group:gpu",
                       body=operation.body_model(**documented["request_example"]))

    assert answer["exporters"]["lshw"] is False, answer


def test_changing_one_field_through_the_model_keeps_the_rest(rig, tmp_path, monkeypatch):
    """
    The model fills every unset optional with None. Written straight into the document those
    blank the port, and the exporter then resolves to nothing on every node - from a PATCH that
    only meant to change an interval.
    """
    operation, _ = _bound("exporters/<exporter>", "PATCH", "set_exporter", tmp_path, monkeypatch)
    model = operation.body_model

    operation(exporter="node", body=model(port=14200))
    answer = operation(exporter="node", body=model(interval="15s"))

    assert answer["fields"] == {"port": 14200, "interval": "15s"}, \
        "an interval-only change dropped the port"


def test_a_write_wakes_the_render_that_reads_it(rig, monkeypatch):
    """
    A render's bare manifest input is compared plugin-qualified, so a bare kind wakes nothing
    and the change waits for an unrelated node to move. The symptom is a deviation that applies
    on the controller nobody used.
    """
    from trixd.core.render import engine
    from trixd.plugins.prometheus import backend as prometheus

    woken = []
    monkeypatch.setattr(engine, "current",
                        lambda: type("E", (), {"notify": lambda self, changed:
                                               woken.append(changed) or []})())
    monkeypatch.setattr(prometheus, "renders", engine.current)

    prometheus.Backend().set_applied("cluster", {"exporters": {"node": True}})

    assert woken, "nothing was notified at all"
    # Against the render's own matcher and this plugin's declared inputs, so renaming an input
    # breaks the test rather than leaving it green while the render stops waking.
    import yaml
    from trixd.core.plugins import manifest as manifests
    here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    parsed = manifests.parse(yaml.safe_load(
        open(os.path.join(here, "trixd/plugins/prometheus/manifest.yaml"), encoding="utf-8")))
    targets = [e for e in parsed.endpoints if e.path == "renders/targets"][0]
    render = engine.Render("prometheus", "renders/targets", targets.render, lambda: [])
    assert all(render.wants(key) for key in woken), \
        f"notified {woken}, which the targets render does not match"


def test_a_site_cannot_rename_the_labels_everything_groups_by(rig, tmp_path, monkeypatch):
    """
    Dashboards group by exporter, luna_group and hostname - 122 queries on luna_group alone -
    so a label carried from the file must not be able to take one of those names.
    """
    backend = _prometheus_rig(tmp_path, monkeypatch,
                              {"node001": {"hostname": "node001.cluster", "group": "compute"}})
    backend.config({"exporters_file": _factory_file(tmp_path, {"nodes": {
        "node": {"port": 14200,
                 "labels": {"exporter": "node_v2", "hostname": "elsewhere", "rack": "7"}}}})})

    labels = backend.render_targets()[0]["labels"]

    assert labels["exporter"] == "node" and labels["hostname"] == "node001.cluster"
    assert labels["rack"] == "7", "a label of the site's own was dropped"


def test_a_label_prometheus_cannot_parse_does_not_take_the_document_down(rig, tmp_path,
                                                                        monkeypatch):
    """
    http_sd refuses the whole response over one invalid label, so one site's typo would stop
    every target being discovered rather than its own. A name it will not accept is dropped; a
    bare integer is what an operator plainly meant and is carried as its string.
    """
    backend = _prometheus_rig(tmp_path, monkeypatch,
                              {"node001": {"hostname": "node001.cluster", "group": "compute"}})
    backend.config({"exporters_file": _factory_file(tmp_path, {"nodes": {
        "node": {"port": 14200, "labels": {"gpu-type": "a100", "rack": 7}}}})})

    labels = backend.render_targets()[0]["labels"]

    assert "gpu-type" not in labels, "a label name Prometheus refuses was emitted"
    assert labels["rack"] == "7", "a bare integer label was thrown away rather than carried"
    assert labels["exporter"] == "node"


def test_a_port_where_a_mapping_belongs_does_not_stop_discovery(rig, tmp_path, monkeypatch):
    """
    An ordinary typo in the file must not reach the render: an exception there leaves a
    restarted daemon with no document at all, which answers 404 to every poll.
    """
    backend = _prometheus_rig(tmp_path, monkeypatch,
                              {"node001": {"hostname": "node001.cluster", "group": "compute"}})
    backend.config({"exporters_file": _factory_file(tmp_path, {"nodes": {"node": 14200}})})

    rendered = backend.render_targets()

    assert rendered, "a typo emptied the service discovery document"
    assert {entry["labels"]["exporter"] for entry in rendered} == {"node", "ipmi", "nvidia",
                                                                   "slurm_job", "lshw"}, \
        "the file was refused but the shipped baseline did not take over"


def test_an_exporter_with_no_port_cannot_take_the_whole_document_down(rig, tmp_path,
                                                                      monkeypatch):
    """
    An entry with no port is left out of the render, not rendered without one.

    A target is an address and a port, and the render reads that port directly, so an entry
    reaching it without one raises - and a raise there is not one exporter missing but the
    whole document: http_sd is answered nothing and every node on the cluster leaves the
    scrape pool at once. Two ordinary things produce such an entry, and neither is refused
    where it is read: a port in the file that is not a number, which is dropped while the
    rest of the entry is kept, and a scope naming an exporter nothing has given a port.
    """
    from trixd.utils import declarations

    backend = _prometheus_rig(tmp_path, monkeypatch,
                              {"node001": {"hostname": "node001.cluster", "group": "compute"}})
    backend.config({"exporters_file": _factory_file(tmp_path, {
        "nodes": {"node": {"port": "14200"}, "lshw": {"port": 14208}},
        "controllers": {"ha": {"port": 14205}},
        "hosts": {"controller1": {"address": "10.141.255.254"}}})})
    declarations.write("prometheus", "exporter-scope", "cluster",
                       {"telegraf": {"interval": "30s"}})

    try:
        document = backend.render_targets()
    except Exception as error:                      # pylint: disable=broad-except
        # Named here rather than left to the traceback: what this pins is that the render
        # survives such an entry at all, so the failure has to say so rather than read as
        # an accident of the harness.
        pytest.fail(f"an exporter with no port took service discovery down: {error!r}")

    assert sorted(entry["labels"]["exporter"] for entry in document) == ["ha", "lshw"], (
        "service discovery lost the exporters that do have a port, or rendered one that "
        "has none")
    assert all(":" in entry["targets"][0] and not entry["targets"][0].endswith(":")
               for entry in document), "a target was rendered without a port"


def test_an_interval_reaches_prometheus_or_it_is_not_a_feature(rig, tmp_path, monkeypatch):
    """
    http_sd carries a per-target interval only as __scrape_interval__. Stored, echoed back and
    never emitted, the field would be a setting that reads as applied and changes nothing.
    """
    backend = _prometheus_rig(tmp_path, monkeypatch,
                              {"node001": {"hostname": "node001.cluster", "group": "compute"}})
    backend.config({"exporters_file": _factory_file(tmp_path, {"nodes": {
        "lshw": {"port": 14208, "interval": "5m", "timeout": "30s"}}})})

    labels = backend.render_targets()[0]["labels"]

    assert labels["__scrape_interval__"] == "5m", "the interval never reached the target"
    assert labels["__scrape_timeout__"] == "30s"


def test_the_listing_says_when_it_is_not_reading_the_file(rig, tmp_path, monkeypatch):
    """
    Comparing two controllers is the endpoint's purpose. Reporting the exporters built into the
    daemon under the file's own path and digest tells the operator the files differ in content
    when the truth is that one controller is not reading its file at all.
    """
    backend = _prometheus_rig(tmp_path, monkeypatch, {})
    backend.config({"exporters_file": str(tmp_path / "there-is-no-such-file.yaml")})

    factory = backend.list_exporters()["factory"]

    assert factory["read"] is False
    assert factory["reason"], "no reason was given for not using the file"
    assert backend.list_exporters()["factory"]["nodes"], "the fallback is not reported at all"


def test_the_api_refuses_a_shape_the_render_cannot_use(rig, tmp_path, monkeypatch):
    """
    The file's reader checks what it reads; the API is the other way in. A labels value that is
    not a mapping reaches the render otherwise, and after a restart there is no document at all
    - which is 404 to every poll, on both controllers, from one authenticated call.
    """
    import pytest
    from trixd.common.errors import BadRequest

    backend = _prometheus_rig(tmp_path, monkeypatch, {})

    with pytest.raises(BadRequest):
        backend.set_applied("cluster", {"exporters": {"node": {"labels": "rack=7"}}})
    with pytest.raises(BadRequest):
        backend.set_exporter("node", {"labels": "rack=7"})


def test_a_label_sent_as_a_number_is_held_as_text(rig, tmp_path, monkeypatch):
    """
    Prometheus refuses the whole targets document for one label that is not text.
    """
    backend = _prometheus_rig(tmp_path, monkeypatch, {})

    defined = backend.set_exporter("node", {"labels": {"rack": 7}})
    applied = backend.set_applied("cluster", {"exporters": {"node": {"labels": {"row": 3}},
                                                            "lshw": False}})

    assert defined["fields"] == {"labels": {"rack": "7"}}
    assert applied["exporters"] == {"node": {"labels": {"row": "3"}}, "lshw": False}


@pytest.mark.parametrize("port", [70000, 0, -1, True])
def test_a_port_nothing_can_listen_on_is_refused_and_ignored_in_the_file(rig, tmp_path,
                                                                        monkeypatch, port):
    """
    A port is a number from 1 to 65535, and true is not one although it counts as a number:
    stored, it is a target nothing answers on. Both routes refuse it, and the file's reader
    leaves it out and says so in the listing.
    """
    from trixd.common.errors import BadRequest

    backend = _prometheus_rig(tmp_path, monkeypatch, {})

    with pytest.raises(BadRequest):
        backend.set_exporter("lshw", {"port": port})
    with pytest.raises(BadRequest):
        backend.set_applied("group:gpu", {"exporters": {"lshw": {"port": port}}})

    backend.config({"exporters_file": _factory_file(tmp_path, {
        "nodes": {"node": {"port": 14200}, "lshw": {"port": port, "interval": "5m"}}})})
    factory = backend.list_exporters()["factory"]
    assert factory["nodes"]["lshw"] == {"interval": "5m"}, factory["nodes"]
    assert any("lshw" in said and "port" in said for said in factory["ignored"]), factory


@pytest.mark.parametrize("deviation", ["yes", 1, ["port", 14208]])
def test_a_deviation_is_false_true_or_fields(rig, tmp_path, monkeypatch, deviation):
    """
    Anything else stored for an exporter reads as on and is warned about for every node on
    every render, so it is refused where it is sent; null stays, being how one is cleared.
    """
    from trixd.common.errors import BadRequest

    backend = _prometheus_rig(tmp_path, monkeypatch, {})

    with pytest.raises(BadRequest, match="lshw"):
        backend.set_applied("group:gpu", {"exporters": {"lshw": deviation}})
    held = backend.set_applied("group:gpu", {"exporters": {"lshw": None, "node": True}})
    assert held["exporters"] == {"lshw": None, "node": True}, held


def test_a_refused_field_is_named_with_its_exporter_and_value(rig, tmp_path, monkeypatch):
    """
    The refusal is the caller's only account of what was wrong with the body, so it says
    which exporter, which field and what was sent, on both routes.
    """
    from trixd.common.errors import BadRequest

    backend = _prometheus_rig(tmp_path, monkeypatch, {})

    with pytest.raises(BadRequest) as scope:
        backend.set_applied("group:gpu", {"exporters": {"node": {"interval": "soon"}}})
    with pytest.raises(BadRequest) as definition:
        backend.set_exporter("lshw", {"timeout": "later"})
    assert all(word in str(scope.value) for word in ("node", "interval", "soon")), scope.value
    assert all(word in str(definition.value) for word in ("lshw", "timeout", "later")), \
        definition.value


def test_two_scope_changes_at_one_version_keep_both_exporters(rig, tmp_path, monkeypatch,
                                                              interleave_once):
    """
    The exporter routes read in one session and wrote in another, so two operators changing
    different exporters of one scope each kept their own and dropped the other's - each
    answered 200 with the deviation it sent, only one of which was stored.
    """
    backend = _prometheus_rig(tmp_path, monkeypatch, {})

    fired = interleave_once(lambda: backend.set_applied("cluster",
                                                        {"exporters": {"ipmi": False}}))

    answer = backend.set_applied("cluster", {"exporters": {"node": True}})

    assert fired, "the other change never ran, so nothing interleaved"
    assert answer["exporters"].get("ipmi") is False, \
        "the change that landed first was overwritten, and its caller was answered 200"
    assert answer["exporters"].get("node") is True, \
        "the change that won lost its own exporter"


def test_a_path_word_cannot_be_taken_as_an_exporter_name(rig, tmp_path, monkeypatch):
    """
    PATCH /exporters/applied with the scope left off matches the one-segment route, so without
    this it defines an exporter named after the path word and scrapes it on every node.
    """
    import pytest
    from trixd.common.errors import BadRequest

    backend = _prometheus_rig(tmp_path, monkeypatch, {})

    with pytest.raises(BadRequest):
        backend.set_exporter("applied", {"port": 14200})


def test_a_bad_entry_in_one_section_does_not_cost_the_others(rig, tmp_path, monkeypatch):
    """
    Refusing the whole file for one typo takes away the sections that were right: a mistake in
    hosts would cost every node its exporters, which is a far bigger loss than the mistake.
    """
    backend = _prometheus_rig(tmp_path, monkeypatch,
                              {"node001": {"hostname": "node001.cluster", "group": "compute"}})
    backend.config({"exporters_file": _factory_file(tmp_path, {
        "nodes": {"node": {"port": 14200}, "amd": {"port": 14209}},
        "hosts": {"ctrl1.cluster": "10.141.255.252"}})})      # a string where a mapping belongs

    rendered = backend.render_targets()

    assert {e["labels"]["exporter"] for e in rendered} == {"node", "amd"}, \
        "a typo in hosts took the node section down with it"
    assert not [e for e in rendered if e["labels"].get("luna_group") == "controller"], \
        "the refused host was scraped anyway"


def test_a_timeout_sent_to_the_route_is_not_quietly_dropped(rig, tmp_path, monkeypatch):
    """
    A field the handler emits but the schema does not declare is dropped by the model before
    the handler ever sees it, and the call still answers 200 - a setting that reads as applied
    and does nothing, which is the whole defect this field was added to fix.
    """
    operation, _ = _bound("exporters/<exporter>", "PATCH", "set_exporter", tmp_path, monkeypatch)
    model = operation.body_model

    answer = operation(exporter="lshw", body=model(port=14208, timeout="10s"))

    assert answer["fields"].get("timeout") == "10s", \
        f"the timeout never reached the handler: {answer['fields']}"


def test_a_port_sent_as_a_boolean_is_refused_by_the_route(rig, tmp_path, monkeypatch):
    """
    Over HTTP, because the conversion happened in front of the handler: true became port 1,
    the handler's own check saw a valid port, and every node got a target on it.
    """
    from starlette.testclient import TestClient
    from trixd.core.plugins import loader

    _prometheus_rig(tmp_path, monkeypatch, {})
    assert loader.load(rig, "prometheus").state == "loaded"
    client = TestClient(rig)
    token = client.post(f"{API_PREFIX}/auth/token",
                        json={"username": "tester", "password": "secret"})
    assert token.status_code == 201, token.text
    headers = {"x-access-tokens": token.json()["token"]}
    route = f"{API_PREFIX}/prometheus/exporters/probe"

    answer = client.patch(route, headers=headers, json={"port": True})

    assert answer.status_code == 422, answer.text
    assert [error["loc"] for error in answer.json()["detail"]] == [["body", "port"]], answer.text
    assert "probe" not in client.get(f"{API_PREFIX}/prometheus/exporters",
                                     headers=headers).text
    assert client.patch(route, headers=headers, json={"port": 14200}).status_code == 200


def test_a_duration_that_is_not_one_is_refused_on_both_routes(rig, tmp_path, monkeypatch):
    """
    A bare number is not a duration: Prometheus's own parser rejects __scrape_interval__ and
    drops the target, silently from here. The scope route takes a free mapping, so without a
    check of its own it would accept what the typed route refuses - one field, two answers.
    """
    import pytest
    from trixd.common.errors import BadRequest

    backend = _prometheus_rig(tmp_path, monkeypatch, {})

    with pytest.raises(BadRequest):
        backend.set_applied("group:gpu", {"exporters": {"node": {"interval": 30}}})
    with pytest.raises(BadRequest):
        backend.set_exporter("node", {"port": "14200 "})


def test_no_verb_takes_a_path_word_as_an_exporter_name(rig, tmp_path, monkeypatch):
    """
    Derived from the manifest rather than from a list someone keeps by hand: every literal word
    that appears as a path segment under exporters/ must be refused as an exporter name, on
    every verb bound to the one-segment route. A new route adds a new word for free.
    """
    import pytest
    import yaml
    from trixd.common.errors import BadRequest
    from trixd.plugins.prometheus import backend as prometheus

    here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    document = yaml.safe_load(open(os.path.join(here, "trixd/plugins/prometheus/manifest.yaml"),
                                   encoding="utf-8"))
    words = set()
    for endpoint in document["endpoints"]:
        parts = endpoint["path"].split("/")
        if parts[0] == "exporters":
            words.update(p for p in parts[1:] if not p.startswith("<"))
    assert words, "no path words were found under exporters/, so this test proves nothing"
    assert words <= set(prometheus.RESERVED), \
        f"{words - set(prometheus.RESERVED)} can be taken as an exporter name"

    backend = _prometheus_rig(tmp_path, monkeypatch, {})
    for word in words:
        with pytest.raises(BadRequest):
            backend.set_exporter(word, {"port": 14200})
        with pytest.raises(BadRequest):
            backend.remove_exporter(word)


def test_a_section_written_empty_means_nothing_here(rig, tmp_path, monkeypatch):
    """
    The delicate half of the rule: a section emptied by refusals falls back to what the daemon
    was built with, while one an operator deliberately wrote empty means none - and only this
    pins the second, so loosening the condition would silently start scraping five ports.
    """
    backend = _prometheus_rig(tmp_path, monkeypatch,
                              {"node001": {"hostname": "node001.cluster", "group": "compute"}})
    backend.config({"exporters_file": _factory_file(tmp_path, {
        "nodes": {}, "controllers": {"ha": {"port": 14205}},
        "hosts": {"ctrl1.cluster": {"address": "10.0.0.1"}}})})

    rendered = backend.render_targets()

    assert not [e for e in rendered if e["labels"].get("hostname") == "node001.cluster"], \
        "an empty nodes section fell back to the exporters built into the daemon"
    assert [e for e in rendered if e["labels"].get("luna_group") == "controller"], \
        "the controllers went with it"


def test_the_listing_says_what_the_file_lost(rig, tmp_path, monkeypatch):
    """
    The file is forgiving on purpose, so the one place an operator can see what it forgave is
    the API - a log line from start-up has rotated long before anyone diffs the two.
    """
    backend = _prometheus_rig(tmp_path, monkeypatch, {})
    backend.config({"exporters_file": _factory_file(tmp_path, {"nodes": {
        "node": {"port": 14200, "labels": {"gpu-type": "a100"}},
        "lshw": {"port": 14208, "interval": 30}}})})

    listed = backend.list_exporters()["factory"]

    assert listed["read"] is True
    assert any("gpu-type" in line for line in listed["ignored"]), listed["ignored"]
    assert any("interval" in line for line in listed["ignored"]), listed["ignored"]


def test_a_hardware_string_cannot_break_the_selector(rig, monkeypatch):
    """
    Hardware strings come off the node and carry whatever the vendor wrote: an inch mark in
    a disk's product string is ordinary. Interpolated raw it closes the quote early, and the
    real promtool then refuses the whole file - "unexpected identifier ... in label
    matching" - which aborts the reload and leaves Prometheus serving its previous
    configuration, so every later rule change is silently not applied.

    Asserted over every label at once, so a value put into a selector without the escape is
    caught here rather than on a cluster. It has to be caught here: promtool is not
    installed everywhere, so the check at write time cannot be what closes this.
    """
    from trixd.plugins.prometheus.backend import (COMPONENT_LABELS, MATCHER, Backend,
                                                  quoted)

    awkward = '2.5" SATA\\ SSD'
    component = {label: awkward for label in COMPONENT_LABELS}
    backend = Backend()
    monkeypatch.setattr(backend, "_components", lambda host: [component])
    monkeypatch.setattr(backend, "settings", lambda: {})

    expr = backend._generate_hw_rules("node001")["groups"][0]["rules"][0]["expr"]
    carried = {key: value for key, _, value in MATCHER.findall(expr)}

    # The values, not the number of them: the matcher pattern re-synchronises after a value
    # that closes its quote early, so an unescaped selector still parses as the right COUNT
    # of matchers - each one truncated. Counting them passes either way.
    assert set(carried) == set(COMPONENT_LABELS), carried
    for key, value in carried.items():
        assert value == quoted(awkward), f"{key} carries {value!r}, not the whole string"


def test_a_brace_inside_a_label_value_is_part_of_the_value(rig, tmp_path, monkeypatch):
    """
    What the write-time check must not refuse. A brace and a comma are ordinary characters
    inside a quoted value - {3,} in a matcher's regex is a bounded repetition, not the end
    of the selector - so a check that reads to the first closing brace sees the rest of the
    value as text outside every matcher and refuses legitimate PromQL. These four have to
    be written.

    Both directions in one test, because a check that accepts everything reads exactly like
    a check that works: the value that closes its quote early is what this one exists for,
    and it is still refused.
    """
    from trixd.common.errors import BackendFailure
    from trixd.plugins.prometheus import backend as prometheus

    legitimate = ['node_filesystem_avail_bytes{mountpoint=~"/var/lib/.{3,}"} < 1e9',
                  'up{instance=~"node00{1,3}"} == 0',
                  'absent(lshw_device{product="Mem{DDR4}"})',
                  'rate(http_requests_total{code="200"}[5m]) > 0']
    for expr in legitimate:
        assert prometheus.unaccounted(expr) == "", f"{expr} leaves text no matcher accounts for"

    # The write path itself, not only the check: the document reaches the file.
    backend = _prometheus_rig(tmp_path, monkeypatch, {})
    path = os.path.join(str(tmp_path), prometheus.GENERIC_RULES)
    backend._write_rules(path, {"groups": [{"name": "generic", "rules": [
        {"alert": f"A{number}", "expr": expr}
        for number, expr in enumerate(legitimate)]}]})
    held = open(path, encoding="utf-8").read()
    assert "node00{1,3}" in held, f"a legitimate document was not written: {held}"

    # An inch mark in a product string, interpolated without the escape: the rest of the
    # value is left outside every matcher, which is the break the check exists for.
    with pytest.raises(BackendFailure) as refused:
        backend._write_rules(path, {"groups": [{"name": "generic", "rules": [
            {"alert": "B",
             "expr": 'absent(lshw_device{product="2.5" SATA SSD",vendor="V"})'}]}]})
    said = refused.value.message
    assert 'SATA SSD"' in said, said
    assert prometheus.GENERIC_RULES in said, said
    # Only what is true: text outside the matchers says a value is not quoted as it was
    # meant to be, and says nothing about what Prometheus does with the file it is in.
    assert "refuse the whole file" not in said, said
    assert open(path, encoding="utf-8").read() == held, "the refused document was written"


def test_a_refused_rule_document_is_not_stored(rig, tmp_path, monkeypatch):
    """
    The declaration was written before the documents were rendered, so a PATCH answered 500
    stored the document anyway. From there it replicates to the peer, and every later
    render raises on it before reaching the per-node hardware reconcile underneath - on
    both controllers, until someone sends a rule document again. The render engine keeps
    the previous output and logs that it did, so nothing says the reconcile has stopped.
    """
    from trixd.common.errors import BackendFailure

    backend = _prometheus_rig(tmp_path, monkeypatch,
                              {"node002": {"hostname": "node002.cluster",
                                           "group": "compute"}})
    kept = {"groups": [{"name": "generic", "rules": [
        {"alert": "A", "expr": 'absent(lshw_device{hostname="node002.cluster"})'}]}]}
    backend.rules(body=kept)

    with pytest.raises(BackendFailure):
        backend.rules(body={"groups": [{"name": "generic", "rules": [
            {"alert": "B", "expr": 'absent(lshw_device{product="2.5" SATA SSD"})'}]}]})

    assert backend.rules() == kept, "the refused document was stored"

    # And a render reaches the hardware files: one naming a node Luna no longer has is
    # retired, which is the reconcile the stored document used to raise in front of.
    _hw_file(tmp_path, "node001.cluster", "compute")
    outcome = backend.render_rule_files()
    assert outcome["retired"] == ["trix.hw.node001.cluster.rules"], outcome


def test_writing_a_rule_file_forks_nothing(rig, monkeypatch, tmp_path):
    """
    The check at write time is in process, and has to stay that way. A fork is about 35 ms
    before promtool reads anything, and this runs once per node: at a thousand nodes that
    is 35 s of forks spread over the request threads, and the same again inside the
    reconcile pass that is supposed to return to idle. Measured in process instead: 0.2 ms
    per node for a twenty-component file.

    What promtool adds is the shape of our own rules, which is the same for every node, so
    it is paid once per reload over the files that changed - see _reload_now.
    """
    from trixd.plugins.prometheus import backend as prometheus

    forked = []
    monkeypatch.setattr(prometheus.shell, "run",
                        lambda *args, **kwargs: forked.append(args[0]))

    backend = prometheus.Backend()
    document = {"groups": [{"name": "trinityx_hw", "rules": [
        {"alert": "A", "expr": 'absent(lshw_device{hostname="node001"})'}]}]}
    backend._write_rules(str(tmp_path / "trix.hw.node001.rules"), document)

    assert forked == [], f"writing one node's rule file forked {forked}"


def test_a_refused_reload_reaches_the_answer_where_nobody_is_waiting(rig, monkeypatch,
                                                                     tmp_path):
    """
    Three paths reloaded and dropped the outcome. The files are written either way, so a
    refusal must not turn a completed write into a failure - but dropping it left the one
    case that matters invisible: Prometheus refused the files, went on serving its previous
    configuration, and the answer said the rules were retired.
    """
    from trixd.plugins.prometheus import backend as prometheus

    backend = prometheus.Backend()
    monkeypatch.setattr(backend, "_rules_dir", lambda: str(tmp_path))
    monkeypatch.setattr(backend, "_reload_now", lambda: (False, "exit 1: refused"))
    # One file to retire, so the path that reloads is the one taken.
    written = os.path.join(str(tmp_path), prometheus.HW_RULES.format(host="node001"))
    with open(written, "w", encoding="utf-8") as handle:
        handle.write("---\ngroups: []\n")

    answer = backend.remove_hw_rules("node001")

    assert answer["retired"], "nothing was retired, so the reload path was not taken"
    reloaded = answer.get("reloaded")
    assert reloaded is not None, f"the reload outcome was dropped: {answer}"
    assert reloaded["ok"] is False, answer
    assert "refused" in reloaded["message"], answer


def test_a_renamed_nodes_old_file_does_not_overwrite_its_new_one(rig, monkeypatch, tmp_path):
    """
    After a rename a node has a file under the name it answers to now, and one under the
    name it had. The reconcile read the old one, relabelled it and wrote it to the new one -
    promoting what the node was called over whatever has been written since - and the stamp
    that write set then made the loop skip the real file.
    """
    from trixd.plugins.prometheus import backend as prometheus

    backend = prometheus.Backend()
    monkeypatch.setattr(backend, "_rules_dir", lambda: str(tmp_path))
    # The file under the node's short name is the one that maps to it and yet is not where
    # it belongs - a file whose name answers to no node is retired by another path entirely,
    # so naming the old file something unrelated would not reach this code at all.
    stale = os.path.join(str(tmp_path), prometheus.HW_RULES.format(host="node001"))
    fresh = os.path.join(str(tmp_path),
                         prometheus.HW_RULES.format(host="node001.example.com"))

    def document(marker):
        """One rule naming a host, so which file won is readable afterwards."""
        return {"groups": [{"name": prometheus.HW_GROUP, "rules": [{
            "alert": prometheus.HW_ALERT, "serial": marker,
            "expr": f'absent(lshw_device{{hostname="{marker}",luna_group="compute"}})'}]}]}

    files.write_yaml(stale, document("short-name"))
    files.write_yaml(fresh, document("node001.example.com"))

    outcome = backend._reconcile_hw_rules(
        {"node001": {"hostname": "node001.example.com", "group": "compute"}})

    # The precondition: the stale file was recognised as this node's and dealt with, rather
    # than retired as a file naming nobody - which is a different path and would prove
    # nothing about this one.
    assert outcome["superseded"] == [os.path.basename(stale)], outcome
    assert outcome["retired"] == [], outcome

    kept = _read_yaml_file(fresh)["groups"][0]["rules"][0]
    assert kept["serial"] == "node001.example.com", \
        f"the file the node answers to now carries {kept['serial']!r}, from the stale one"
    assert not os.path.isfile(stale), "the stale file is still there"


def test_two_nodes_sharing_a_short_name_do_not_collapse_onto_one_file(rig, monkeypatch,
                                                                     tmp_path):
    """
    Two nodes whose names differ only past the first dot share a short name. Taking the
    first of them relabelled one node's file to the other and discarded the loser's, so two
    genuinely different nodes ended up as one. Neither file is touched instead: a wrong
    answer here moves one node's rules onto another, which is worse than an old file.
    """
    from trixd.plugins.prometheus import backend as prometheus

    backend = prometheus.Backend()
    monkeypatch.setattr(backend, "_rules_dir", lambda: str(tmp_path))
    path = os.path.join(str(tmp_path), prometheus.HW_RULES.format(host="node001"))
    files.write_yaml(path, {"groups": [{"name": prometheus.HW_GROUP, "rules": [{
        "alert": prometheus.HW_ALERT,
        "expr": 'absent(lshw_device{hostname="node001",luna_group="first"})'}]}]})

    outcome = backend._reconcile_hw_rules({
        "node001.one.example": {"hostname": "node001.one.example", "group": "first"},
        "node001.two.example": {"hostname": "node001.two.example", "group": "second"},
    })

    assert os.path.isfile(path), "the file of a node that cannot be identified was discarded"
    assert outcome["repaired"] == [], outcome
    assert outcome["retired"] == [], outcome
    expr = _read_yaml_file(path)["groups"][0]["rules"][0]["expr"]
    assert 'luna_group="first"' in expr, f"the file was relabelled to a guess: {expr}"


def _read_yaml_file(path: str) -> dict:
    """
    One document off disk, for reading back what a reconcile left.
    """
    import yaml
    with open(path, encoding="utf-8") as handle:
        return yaml.safe_load(handle)


def test_a_plugin_nobody_enabled_plugs_nothing_in(tmp_path, monkeypatch):
    """
    Another plugin reaching for the Luna client imports the luna package on the way, and
    that import used to register the node source and start the Luna poller. So a daemon with
    luna in neither ENABLED nor the plugin directory still polled Luna and still minted
    provision-scoped node tokens, while /system/plugins named neither - and nothing on the
    control surface could stop it, because the import resolves against the Python package
    path rather than the configured directory.

    Anything a plugin offers the daemon belongs in its install(), which the loader calls
    once the plugin has loaded. Asserted on the registries rather than through a rig,
    because what is under test is the import itself.
    """
    import importlib
    import sys

    from trixd.core.render import triggers
    from trixd.core.security import nodes

    # A fresh import of both, with the registries empty, is the condition a daemon starts
    # in. Without dropping them the modules are already imported by an earlier test and the
    # side effect - if it came back - would have happened long ago.
    for module in [name for name in list(sys.modules)
                   if name.startswith("trixd.plugins.luna")
                   or name.startswith("trixd.plugins.prometheus")]:
        sys.modules.pop(module, None)
    monkeypatch.setattr(nodes, "_source", None)
    monkeypatch.setattr(nodes, "_owner", "")
    standing = set(triggers.states())

    importlib.import_module("trixd.plugins.prometheus.backend")

    assert nodes._source is None, \
        "importing another plugin's backend registered a node source, so a daemon that " \
        "never loaded luna would still issue node tokens"
    assert set(triggers.states()) - standing == set(), \
        f"it also started {sorted(set(triggers.states()) - standing)}"


OTHER_NODE_HOST = "node001.aaa"
OTHER_NODE_FILE = f"trix.hw.{OTHER_NODE_HOST}.rules"
OTHER_NODE_MARKER = "a_different_node_owns_this"


def _plant_a_short_name_twin(backend):
    """
    A rule file belonging to a *different* node that happens to share node001's short name.

    Two nodes whose hostnames differ only past the first dot have the same short name, which
    is what makes a bare short name ambiguous. It sorts before node001's own file, so any
    entry point that takes the first match takes this one.
    """
    import os

    import yaml

    path = os.path.join(backend._rules_dir(), OTHER_NODE_FILE)
    with open(path, "w", encoding="utf-8") as handle:
        yaml.safe_dump({"groups": [{"name": OTHER_NODE_MARKER, "rules": [
            {"alert": "SomethingElse", "expr": f'up{{hostname="{OTHER_NODE_MARKER}"}} == 0',
             "labels": {"hostname": OTHER_NODE_MARKER, "luna_group": "other"}}]}]}, handle)
    return path


def _rule_file_digests(backend):
    """
    Every rule file's full contents, live and retired, by name.

    The whole file, not the alert expressions: a relabel rewrites only `labels`, so anything
    comparing expressions alone cannot see one node's file being rewritten for another.
    """
    import hashlib
    import os

    directory = backend._rules_dir()
    found = {}
    for root, _, names in os.walk(directory):
        for name in names:
            path = os.path.join(root, name)
            with open(path, "rb") as handle:
                found[os.path.relpath(path, directory)] = hashlib.sha256(handle.read()).hexdigest()
    return found


def _hw_rules_entry_points(method: str = ""):
    """
    Every caller-facing way into the hardware rule files, derived from the manifest.

    Returned as {handler: how_to_call}. Derived rather than listed so an endpoint or hook
    added to the manifest arrives here without a file to remember to edit - the test below
    fails naming it until it is either asserted or excluded on purpose.

    With a method, only the endpoints that take it, which leaves the hooks out: the readers
    are the endpoints answering GET.
    """
    import os

    import yaml

    from trixd.plugins import prometheus

    manifest = yaml.safe_load(
        open(os.path.join(os.path.dirname(prometheus.__file__), "manifest.yaml"),
             encoding="utf-8"))
    handlers = {entry["handler"] for entry in manifest["endpoints"]
                if str(entry.get("path", "")).startswith("hw-rules")
                and (not method or method in (entry.get("methods") or []))}
    if not method:
        handlers |= set((manifest.get("hooks") or {}).values())
    return handlers


# How each one is asked about node001 by its bare short name, which both files answer to.
# import_hw_rules is called twice: force decides whether the file found is rewritten or a
# fresh one generated, and only the first of those reads the file it found.
ASK_BY_SHORT_NAME = {
    "get_hw_rules": [lambda api: api.get_hw_rules("node001")],
    "list_hw_rules": [lambda api: api.list_hw_rules(
        __import__("types").SimpleNamespace(query_params={"nodes": "node001"}))],
    "import_hw_rules": [lambda api: api.import_hw_rules("node001", {}),
                        lambda api: api.import_hw_rules("node001", {"force": True})],
    "set_hw_rules": [lambda api: api.set_hw_rules({"nodes": [{"node": "node001"}]})],
    "repair_hw_rules": [lambda api: api.repair_hw_rules("node001")],
    "rename_hw_rules": [lambda api: api.rename_hw_rules("node001", {"was": "node001"})],
    "remove_hw_rules": [lambda api: api.remove_hw_rules("node001")],
    "node_updated": [lambda api: api.node_updated("node001")],
    "node_deleted": [lambda api: api.node_deleted("node001")],
}

# _reconcile_hw_rules is deliberately not among them. It takes no name from a caller: it
# works from Luna's whole node list, and a file sharing a short name with a node Luna holds
# is treated there as the name that node answered to before a rename, so discarding it is
# that pass's documented job. Its own ambiguity guard is the node list, and it is covered
# where two nodes in Luna share one short name.
#
# held_hw_rules takes no name either: it answers the file names on disk as they stand, for
# a peer comparing its own, and resolves none of them to a node.
NOT_ASKED_BY_NAME = {"_reconcile_hw_rules", "held_hw_rules"}


def test_no_hardware_rules_route_touches_a_node_that_merely_shares_a_short_name(
        rig, tmp_path, monkeypatch):
    """
    A bare short name that two rule files answer to is refused, on every route, not served.

    Two nodes whose hostnames differ only past the first dot share a short name. Taking the
    first match is how one node's rules were read, rewritten and retired because somebody
    asked about another - and the reconcile pass was taught not to do it while every other
    entry point still did. Enumerated from the manifest so the next route added has to say
    which it is.

    `import_hw_rules` with force is the one row that was already right: force never writes
    to the file it matched, only to the name Luna resolves, so the match cannot send it
    astray. It is asserted anyway - the route is in the class, and that has to stay true.
    """
    import glob

    from trixd.common.errors import NotFound, TrixdError

    declared = _hw_rules_entry_points()
    covered = set(ASK_BY_SHORT_NAME) | NOT_ASKED_BY_NAME
    assert declared <= covered, (
        f"the manifest declares {sorted(declared - covered)} as a way into the hardware "
        f"rules, and this test does not ask it by a short name: add it to "
        f"ASK_BY_SHORT_NAME, or to NOT_ASKED_BY_NAME with the reason")

    damage = []
    for handler, calls in sorted(ASK_BY_SHORT_NAME.items()):
        for index, call in enumerate(calls):
            directory = tmp_path / f"{handler}-{index}"
            directory.mkdir()
            backend, _ = _hw_backend(directory, monkeypatch)
            backend.import_hw_rules("node001", {})
            twin = _plant_a_short_name_twin(backend)
            assert backend._host_of("node001") == "node001.cluster", (
                "Luna does not resolve the bare short name here, so this proves nothing")
            assert os.path.basename(sorted(glob.glob(
                os.path.join(backend._rules_dir(), "trix.hw.*.rules")))[0]) == OTHER_NODE_FILE, (
                "the other node's file no longer sorts first, so taking the first match "
                "would take the right one by luck and this would pass either way")
            before = _rule_file_digests(backend)

            try:
                answer = repr(call(backend))
            except (NotFound, TrixdError) as refusal:
                answer = repr(refusal)

            after = _rule_file_digests(backend)
            moved = {name for name in set(before) | set(after)
                     if before.get(name) != after.get(name)}
            # Collected rather than asserted one at a time: a resolver that goes wrong
            # goes wrong on several routes at once, and the first one to fail says the
            # least about how far it reaches.
            if OTHER_NODE_FILE in moved:
                damage.append(f"{handler}[{index}] rewrote or retired {OTHER_NODE_FILE}")
            if not os.path.isfile(twin):
                damage.append(f"{handler}[{index}] retired another node's rule file")
            # Two ways it shows in an answer: the document itself, and the host a write
            # reports back. A write that finds the wrong file and rewrites it unchanged
            # moves no byte and reports that node001's rules are in order - naming the
            # other node's host as it does so, which is the only trace left.
            if OTHER_NODE_MARKER in answer or OTHER_NODE_HOST in answer:
                damage.append(f"{handler}[{index}] answered for {OTHER_NODE_HOST}: "
                              f"{answer[:120]}")

    assert not damage, ("asked about node001 by a short name two rule files answer to, "
                        "these touched or served the other node's:\n  " + "\n  ".join(damage))


DOTTED_NODE = "node001.b"
DOTTED_NODE_HOST = "node001.b.cluster"
# What only the file planted for node001 carries: the stand-in Prometheus answers another.
SHORT_NODE_SERIAL = "S-memory"


def _as_node(name: str):
    """
    The caller a node's own token makes, through the real gate on that node's own path.
    """
    from trixd.common.constants import ROLE_NONE, TOKEN_KIND_NODE
    from trixd.core.security import gate, tokens

    token = tokens.mint(name, kind=TOKEN_KIND_NODE, node=name)
    return gate.admit(token, ROLE_NONE, TOKEN_KIND_NODE, "PATCH",
                      f"prometheus/hw-rules/{name}", {"node": name})


# How each one is asked about node001.b, a node of its own beside node001. The import is the
# node's own call, so it goes with that node's token; both of its branches are asked, and
# with a label to set, because an import that changes nothing writes nothing either way.
ASK_AS_THE_DOTTED_NODE = {
    "get_hw_rules": [lambda api: api.get_hw_rules(DOTTED_NODE)],
    "list_hw_rules": [lambda api: api.list_hw_rules(
        __import__("types").SimpleNamespace(query_params={"nodes": DOTTED_NODE}))],
    "import_hw_rules": [
        lambda api: api.import_hw_rules(DOTTED_NODE, {"disabled": True},
                                        caller=_as_node(DOTTED_NODE)),
        lambda api: api.import_hw_rules(DOTTED_NODE, {"force": True, "disabled": True},
                                        caller=_as_node(DOTTED_NODE))],
    "set_hw_rules": [
        lambda api: api.set_hw_rules({"nodes": [{"node": DOTTED_NODE, "disabled": True}]}),
        lambda api: api.set_hw_rules({"nodes": [{"node": DOTTED_NODE, "force": True}]})],
    "repair_hw_rules": [lambda api: api.repair_hw_rules(DOTTED_NODE)],
    "rename_hw_rules": [lambda api: api.rename_hw_rules(DOTTED_NODE, {"was": DOTTED_NODE})],
    "remove_hw_rules": [lambda api: api.remove_hw_rules(DOTTED_NODE)],
    "node_updated": [lambda api: api.node_updated(DOTTED_NODE, group="gpu")],
    "node_deleted": [lambda api: api.node_deleted(DOTTED_NODE)],
}

# What reaches the files with a name that is Luna's own, after Luna has dropped node001.b:
# the hooks, which carry the name Luna held, and the import, which goes by its token.
ASK_AFTER_THE_DOTTED_NODE_WENT = {
    "import_hw_rules": lambda api: api.import_hw_rules(
        DOTTED_NODE, {"disabled": True}, caller=_as_node(DOTTED_NODE)),
    "node_updated": lambda api: api.node_updated(DOTTED_NODE, newnodename="node002"),
    "node_deleted": lambda api: api.node_deleted(DOTTED_NODE),
}


def _touched_the_short_node(backend, before: dict, planted: str, answer: str) -> list:
    """
    How a call reached node001's rule file: its bytes, its place on disk, or the answer.
    """
    after = _rule_file_digests(backend)
    found = []
    if after.get(planted) != before[planted]:
        found.append(f"rewrote or retired {planted}")
    # A write that finds the wrong file and changes nothing moves no byte: the host it
    # reports back, or the document it serves, is the only trace.
    if SHORT_NODE_SERIAL in answer or "'hostname': 'node001.cluster'" in answer:
        found.append(f"answered for node001: {answer[:120]}")
    return found


def test_the_gate_refuses_a_dotted_node_s_token_on_the_node_sharing_its_short_name(rig):
    """
    The premise of the tests below: node001.b's token is its own on its own path only, so
    whatever reaches node001's file with it got there past the gate, in the handler.
    """
    from trixd.common.constants import ROLE_NONE, TOKEN_KIND_NODE
    from trixd.common.errors import Forbidden
    from trixd.core.security import gate, tokens

    assert _as_node(DOTTED_NODE).claims.node == DOTTED_NODE
    token = tokens.mint(DOTTED_NODE, kind=TOKEN_KIND_NODE, node=DOTTED_NODE)
    with pytest.raises(Forbidden):
        gate.admit(token, ROLE_NONE, TOKEN_KIND_NODE, "PATCH",
                   "prometheus/hw-rules/node001", {"node": "node001"})


@pytest.mark.parametrize("held_as", ["node001.cluster", "node001"])
def test_no_hardware_rules_route_takes_a_dotted_node_for_the_one_sharing_its_short_name(
        rig, tmp_path, monkeypatch, held_as):
    """
    node001.b is a node of its own: asked about by its whole name, no route reads, rewrites
    or retires the file of node001.

    Looked up by the part before the first dot, node001.b resolved to node001, so its own
    token switched off node001's alerts. Enumerated from the manifest, and with node001's
    file under its hostname and under its bare name, which is what an older file carries.
    """
    from trixd.common.errors import TrixdError

    declared = _hw_rules_entry_points()
    covered = set(ASK_AS_THE_DOTTED_NODE) | NOT_ASKED_BY_NAME
    assert declared <= covered, (
        f"the manifest declares {sorted(declared - covered)} as a way into the hardware "
        f"rules, and this test does not ask it as a dotted node: add it to "
        f"ASK_AS_THE_DOTTED_NODE, or to NOT_ASKED_BY_NAME with the reason")

    planted = f"trix.hw.{held_as}.rules"
    damage = []
    for handler, calls in sorted(ASK_AS_THE_DOTTED_NODE.items()):
        for index, call in enumerate(calls):
            directory = tmp_path / f"{handler}-{index}"
            directory.mkdir()
            backend, _ = _hw_backend(directory, monkeypatch, nodes={
                DOTTED_NODE: {"hostname": DOTTED_NODE_HOST, "group": "gpu"}})
            _hw_file(directory, held_as, "compute")
            before = _rule_file_digests(backend)

            try:
                answer = repr(call(backend))
            except TrixdError as refusal:
                answer = repr(refusal)

            damage += [f"{handler}[{index}] {what}" for what in
                       _touched_the_short_node(backend, before, planted, answer)]

    assert not damage, (f"asked about {DOTTED_NODE}, which Luna holds beside node001, these "
                        f"touched or served node001's:\n  " + "\n  ".join(damage))


@pytest.mark.parametrize("luna_answers", [True, False])
def test_a_dotted_node_luna_dropped_is_not_taken_for_the_one_sharing_its_short_name(
        rig, tmp_path, monkeypatch, luna_answers):
    """
    A hook carries the name Luna held and a node token the name it was minted for, so
    neither is a short name with a domain: once node001.b is gone they find nothing of
    node001's, with Luna answering and with the file names as the only thing to go by.
    """
    from trixd.common.errors import ServiceUnavailable, TrixdError
    from trixd.plugins.prometheus import backend as prometheus

    damage = []
    for handler, call in sorted(ASK_AFTER_THE_DOTTED_NODE_WENT.items()):
        directory = tmp_path / handler
        directory.mkdir()
        backend, _ = _hw_backend(directory, monkeypatch, nodes={
            "node002": {"hostname": "node002.cluster", "group": "gpu"}})
        if not luna_answers:
            class Away:
                """
                Luna, not answering.
                """

                def node(self, name):
                    """
                    No answer for any node.
                    """
                    raise ServiceUnavailable("Luna is not answering")

            monkeypatch.setattr(prometheus, "luna", lambda: Away())
        _hw_file(directory, "node001.cluster", "compute")
        before = _rule_file_digests(backend)

        try:
            answer = repr(call(backend))
        except TrixdError as refusal:
            answer = repr(refusal)

        damage += [f"{handler} {what}" for what in _touched_the_short_node(
            backend, before, "trix.hw.node001.cluster.rules", answer)]

    assert not damage, (f"{DOTTED_NODE} is gone from Luna, and what still carried its name "
                        f"touched or served node001's:\n  " + "\n  ".join(damage))


def test_a_rename_to_a_dotted_name_takes_no_retired_file_of_the_one_sharing_its_short_name(
        rig, tmp_path, monkeypatch):
    """
    A rename looks among the files the reconcile retired for its own. node001's, retired
    because Luna dropped it, is not that of a node now called node001.b.
    """
    backend, _ = _hw_backend(tmp_path, monkeypatch, nodes={
        DOTTED_NODE: {"hostname": DOTTED_NODE_HOST, "group": "gpu"}})
    retired = _hw_file(tmp_path, "node001.cluster", "compute")
    backend._retire(str(retired))
    backend.reconciled_away.add(retired.name)

    backend.node_updated("node005", newnodename=DOTTED_NODE)

    live = [path.name for path in tmp_path.glob("trix.hw.*.rules")]
    assert live == [], f"node001's retired rules came back as node001.b's: {live}"
    assert backend.reconciled_away == {retired.name}


def _counting_luna(monkeypatch) -> list:
    """
    Every name Luna is asked for from here on, in order.
    """
    from trixd.plugins.prometheus import backend as prometheus

    answering, asked = prometheus.luna(), []

    class Counted:
        """
        Luna, noting every name it is asked for.
        """

        def node(self, name):
            """
            The record, and the name noted.
            """
            asked.append(name)
            return answering.node(name)

    monkeypatch.setattr(prometheus, "luna", lambda: Counted())
    return asked


def test_a_node_is_asked_for_by_its_whole_name_first_and_by_its_short_name_only_then(
        rig, tmp_path, monkeypatch):
    """
    What the whole-name lookup must leave as it was: a name without a dot costs Luna one
    call, on the route every node takes at boot, and a node addressed by its hostname is
    still that node. A domain that is not its hostname's names no node.
    """
    backend, _ = _hw_backend(tmp_path, monkeypatch, nodes={
        "node003": {"hostname": "node003.cluster", "group": "gpu"},
        DOTTED_NODE: {"hostname": DOTTED_NODE_HOST, "group": "gpu"}})
    own = _hw_file(tmp_path, "node003.cluster", "gpu")
    older = _hw_file(tmp_path, "node003", "gpu")
    asked = _counting_luna(monkeypatch)

    assert backend._hw_paths("node003") == [str(own), str(older)]
    assert asked == ["node003"], f"a name without a dot cost Luna {asked}"
    assert backend._hw_paths("node003.cluster") == [str(own), str(older)], \
        "a node addressed by its hostname no longer finds its files"
    assert backend._host_of("node003.cluster") == "node003.cluster"
    assert backend._hw_paths("node003.other") == []
    assert backend._host_of("node003.other") == "node003.other"
    del asked[:]
    assert backend._hw_paths(DOTTED_NODE) == []
    assert asked == [DOTTED_NODE], f"a dotted node Luna holds cost Luna {asked}"
    del asked[:]
    assert backend._hw_paths("node009") == []
    assert asked == ["node009"], f"a name without a dot that Luna lacks cost Luna {asked}"


DOTTED_NODE_FILE = f"trix.hw.{DOTTED_NODE_HOST}.rules"

# What finds files by their names for node001, which Luna no longer holds, while it does
# hold node001.b. The last one looks among the files the reconcile retired.
BY_FILE_NAME_FOR_THE_SHORT_NODE = {
    "get": (False, lambda api: api.get_hw_rules("node001")),
    "remove": (False, lambda api: api.remove_hw_rules("node001")),
    "delete hook": (False, lambda api: api.node_deleted("node001")),
    "delete hook, delivered twice": (False, lambda api: [api.node_deleted("node001"),
                                                         api.node_deleted("node001")]),
    "rename hook": (False, lambda api: api.node_updated("node001", newnodename="node009")),
    "rename hook, from a retired file": (
        True, lambda api: api.node_updated("node001", newnodename="node009")),
}


@pytest.mark.parametrize("asked", sorted(BY_FILE_NAME_FOR_THE_SHORT_NODE))
def test_a_file_found_by_its_name_is_not_taken_from_a_longer_named_node_luna_holds(
        rig, tmp_path, monkeypatch, asked):
    """
    node001 is gone and left no file. trix.hw.node001.b.cluster.rules starts with its name
    and is node001.b's, which Luna holds: not served, retired or carried to a new name.
    """
    from trixd.common.errors import TrixdError

    retired_first, call = BY_FILE_NAME_FOR_THE_SHORT_NODE[asked]
    backend, _ = _hw_backend(tmp_path, monkeypatch, nodes={
        "node001": None, DOTTED_NODE: {"hostname": DOTTED_NODE_HOST, "group": "gpu"},
        "node009": {"hostname": "node009.cluster", "group": "compute"}})
    theirs = _hw_file(tmp_path, DOTTED_NODE_HOST, "gpu")
    if retired_first:
        backend._retire(str(theirs))
        backend.reconciled_away.add(theirs.name)
    before = _live_rule_files(tmp_path)

    try:
        answer = repr(call(backend))
    except TrixdError as refusal:
        answer = repr(refusal)

    assert _live_rule_files(tmp_path).keys() == before.keys(), (
        f"asked about node001, which has no file, {DOTTED_NODE}'s was taken: {answer}")
    assert _live_rule_files(tmp_path) == before, answer
    assert SHORT_NODE_SERIAL not in answer, f"{DOTTED_NODE}'s rules were served: {answer[:120]}"


def test_a_deleted_node_s_own_file_is_retired_beside_a_longer_named_node_s(
        rig, tmp_path, monkeypatch):
    """
    The same search still finds what is node001's own, and no longer gives up because
    node001.b's file starts with the same name.
    """
    backend, _ = _hw_backend(tmp_path, monkeypatch, nodes={
        "node001": None, DOTTED_NODE: {"hostname": DOTTED_NODE_HOST, "group": "gpu"}})
    _hw_file(tmp_path, "node001.cluster", "compute")
    _hw_file(tmp_path, DOTTED_NODE_HOST, "gpu")

    answer = backend.node_deleted("node001")

    assert sorted(_live_rule_files(tmp_path)) == [DOTTED_NODE_FILE], answer


def _hand_over(handler, variables: dict, body, caller=None):
    """
    A handler called as the binder calls it. Without a caller it is what the other
    controller does with a replicated call: the path variables and the body, nothing else.
    """
    from trixd.core.plugins import binder

    return binder._call(handler, {**variables, "body": body, "caller": caller})


def _live_rule_files(directory) -> dict:
    """
    The rule files Prometheus loads from one controller's directory, by name.
    """
    return {path.name: path.read_text(encoding="utf-8")
            for path in directory.glob("trix.hw.*.rules")}


@pytest.mark.parametrize("entry", [{"disabled": True}, {"force": True}])
def test_a_batch_import_delivered_after_its_dotted_node_left_luna_touches_no_other_node(
        rig, tmp_path, monkeypatch, entry):
    """
    A replicated call can arrive long after it was made. node001.b has left Luna by then,
    and the batch written for it is declined, not applied to node001.
    """
    backend, _ = _hw_backend(tmp_path, monkeypatch)
    _hw_file(tmp_path, "node001.cluster", "compute")
    before = _live_rule_files(tmp_path)

    answer = _hand_over(backend.set_hw_rules, {}, {"nodes": [{"node": DOTTED_NODE, **entry}]})

    assert _live_rule_files(tmp_path) == before, (
        f"a batch for {DOTTED_NODE}, which Luna no longer holds, changed the rule files: "
        f"{answer}")
    assert [item["ok"] for item in answer["nodes"]] == [False], answer


@pytest.mark.parametrize("held", [True, False])
def test_a_token_on_a_path_naming_another_node_writes_on_neither_controller(
        rig, tmp_path, monkeypatch, held):
    """
    The gate takes node001's token on the path node001.b. This controller goes by the token
    and the other one is handed the path alone, so taken here it is node001's file on one
    and node001.b's on the other. Refused before anything is written, whether Luna holds
    a node001.b or not.
    """
    from trixd.common.constants import ROLE_NONE, TOKEN_KIND_NODE
    from trixd.common.errors import Forbidden
    from trixd.core.security import gate, tokens
    from trixd.plugins.prometheus import backend as prometheus

    here, there = tmp_path / "here", tmp_path / "there"
    for directory in (here, there):
        directory.mkdir()
        _hw_file(directory, "node001.cluster", "compute")
    origin, _ = _hw_backend(here, monkeypatch, nodes={
        DOTTED_NODE: {"hostname": DOTTED_NODE_HOST, "group": "gpu"}} if held else None)
    peer = prometheus.Backend()
    peer._rules_dir = lambda: str(there)
    before = _live_rule_files(here)
    caller = gate.admit(tokens.mint("node001", kind=TOKEN_KIND_NODE, node="node001"),
                        ROLE_NONE, TOKEN_KIND_NODE, "PATCH",
                        f"prometheus/hw-rules/{DOTTED_NODE}", {"node": DOTTED_NODE})

    refused = False
    try:
        _hand_over(origin.import_hw_rules, {"node": DOTTED_NODE}, {"disabled": True}, caller)
        _hand_over(peer.import_hw_rules, {"node": DOTTED_NODE}, {"disabled": True})
    except Forbidden:
        refused = True

    assert _live_rule_files(here) == _live_rule_files(there), (
        f"the two controllers hold different rules after one call: "
        f"{sorted(_live_rule_files(here))} here, {sorted(_live_rule_files(there))} there")
    assert _live_rule_files(here) == before, "node001's token changed rules on node001.b's path"
    assert refused


def test_a_token_on_its_node_s_hostname_is_taken_alike_on_both_controllers(
        rig, tmp_path, monkeypatch):
    """
    A name without a dot is also the node's on a path spelling its hostname, here and where
    the call is replicated to. The node's own name, which is what a node sends at boot,
    costs Luna the one call it always did.
    """
    from trixd.common.constants import ROLE_NONE, TOKEN_KIND_NODE
    from trixd.core.security import gate, tokens
    from trixd.plugins.prometheus import backend as prometheus

    backend, _ = _hw_backend(tmp_path, monkeypatch)
    _hw_file(tmp_path, "node001.cluster", "compute")
    asked = _counting_luna(monkeypatch)
    said = []
    monkeypatch.setattr(prometheus.LOGGER, "info",
                        lambda message, *args: said.append(message % args))

    _hand_over(backend.import_hw_rules, {"node": "node001"}, {}, _as_node("node001"))
    assert asked == ["node001"], f"a node's import under its own name cost Luna {asked}"

    caller = gate.admit(tokens.mint("node001", kind=TOKEN_KIND_NODE, node="node001"),
                        ROLE_NONE, TOKEN_KIND_NODE, "PATCH",
                        "prometheus/hw-rules/node001.cluster", {"node": "node001.cluster"})
    for body, sent_by in (({"disabled": True}, caller), ({"nhc": False}, None)):
        del said[:]
        answer = _hand_over(backend.import_hw_rules, {"node": "node001.cluster"}, body, sent_by)
        assert answer == {"hostname": "node001.cluster", "rules": 2, "changed": True}, answer
        # What a token writes is said under the node it names, not under the path's spelling.
        named = "node001" if sent_by else "node001.cluster"
        assert any(line.startswith(f"hardware rules written for {named} at")
                   for line in said), said
    assert sorted(_live_rule_files(tmp_path)) == ["trix.hw.node001.cluster.rules"]


def test_listing_the_hardware_rules_answers_for_the_whole_estate_by_default(
        rig, tmp_path, monkeypatch):
    """
    No arguments means every node held, each with its document.

    There are consumers that need the estate in one answer, so the full document for every
    node is the contract rather than an oversight. Narrowing the default - to counts, or to
    a page - would not fail for them: they would get a thinner answer and no error, which is
    the worst way for this to break. Pinned here because the size of that answer reads like
    a defect to anyone meeting it for the first time, and it is not one.
    """
    import glob
    from types import SimpleNamespace

    from trixd.plugins.prometheus.backend import _hw_host

    backend, _ = _hw_backend(tmp_path, monkeypatch)
    backend.import_hw_rules("node001", {})
    _plant_a_short_name_twin(backend)
    held = sorted(_hw_host(path) for path in
                  glob.glob(os.path.join(backend._rules_dir(), "trix.hw.*.rules")))

    answer = backend.list_hw_rules(SimpleNamespace(query_params={}))["nodes"]

    assert [entry["node"] for entry in answer] == held, "not every node held was answered for"
    assert all(entry["exists"] and "document" in entry and entry["document"] for entry in answer), (
        "the default answer no longer carries each node's rule file")


def _get_says_held(backend, node: str) -> bool:
    """
    Whether the route for one node serves a rule file for it.
    """
    from trixd.common.errors import NotFound

    try:
        return bool(backend.get_hw_rules(node))
    except NotFound:
        return False


def _list_says_held(backend, node: str) -> bool:
    """
    Whether the listing says this node's rules are held.
    """
    from types import SimpleNamespace

    answer = backend.list_hw_rules(SimpleNamespace(query_params={"nodes": node}))["nodes"]
    return bool(answer[0]["exists"])


# How each reader is asked whether one node's rules are held, keyed by its handler so the
# manifest decides which readers the test below covers.
HELD_BY_READER = {"get_hw_rules": _get_says_held, "list_hw_rules": _list_says_held}


def test_every_reader_agrees_whether_a_node_holds_hardware_rules(rig, tmp_path, monkeypatch):
    """
    One node, one question, one answer, whichever reader is asked it.

    A node's rule files are the ones Luna names for it, and a node whose name and hostname
    differ in their short form answers to neither by file name alone. A reader resolving by
    file name says nothing is held for it while the file sits on disk and the other reader
    serves that same file - which reaches a caller as a node that both has and has not got
    rules, and sends a manager regenerating what is already there. Enumerated from the
    manifest rather than named, so a reader added to it arrives here and has to answer.
    """
    # held_hw_rules lists file names and is asked about no node, so it has no answer to
    # disagree with: a node is resolved by the two readers below, never by that list.
    readers = _hw_rules_entry_points(method="GET") - {"held_hw_rules"}
    assert readers <= set(HELD_BY_READER), (
        f"the manifest declares {sorted(readers - set(HELD_BY_READER))} as a way to read "
        f"the hardware rules, and this test does not ask it whether a node's rules are "
        f"held: add it to HELD_BY_READER")

    backend, _ = _hw_backend(tmp_path, monkeypatch, nodes={
        "node042": {"hostname": "sled07.cluster", "group": "compute"}})
    backend.import_hw_rules("node042", {})
    held_file = prometheus_module().HW_RULES.format(host="sled07.cluster")
    assert os.path.isfile(os.path.join(backend._rules_dir(), held_file)), (
        "nothing was written under the hostname, so there is no resolution to disagree on")
    assert "node042" not in held_file, (
        "the file name carries the node's own name, so a reader resolving by file name "
        "finds it as well and this would pass either way")

    answers = {name: ask(backend, "node042") for name, ask in sorted(HELD_BY_READER.items())}

    assert set(answers.values()) == {True}, (
        f"node042's rule file is on disk as {held_file}, and the readers do not agree that "
        f"it is held: {answers}")

    # A name Luna does not hold, that no file carries either: not held, on every reader.
    unheld = {name: ask(backend, "node999") for name, ask in sorted(HELD_BY_READER.items())}
    assert set(unheld.values()) == {False}, (
        f"Luna holds no node999 and no file names one, and the readers answer: {unheld}")


def _plugin_whose_install_fails(tmp_path, name: str, before: str = "",
                                raising: bool = True) -> None:
    """
    A plugin on disk that loads, whose install() runs `before` and then raises.

    Called again for the same name it rewrites install() alone, so a test can load a
    version that plugs itself in - `raising` false - and then reload one that will not.
    """
    from trixd.core.plugins import scaffold

    if not os.path.isdir(tmp_path / "plugins" / name):
        scaffold.new(name, str(tmp_path / "plugins"))
    (tmp_path / "plugins" / name / "__init__.py").write_text(
        'class Poll:\n    """A trigger that is started, stopped and asked its state."""\n\n'
        '    def state(self) -> dict:\n        """What health would publish."""\n'
        '        return {"answering": True}\n\n'
        '    def start(self) -> None:\n        """Asked to begin."""\n\n'
        '    def shutdown(self) -> None:\n        """Asked to stop."""\n\n\n'
        'class Source:\n    """A node source the sign-in route can ask about a node."""\n\n'
        '    def node(self, name: str) -> dict:\n'
        '        """Not a node this one knows, which is an answer rather than a refusal."""\n'
        '        return {}\n\n\n'
        'def install() -> None:\n'
        '    """Plug in, as far as it gets."""\n'
        f'{before}'
        + ('    raise RuntimeError("this plugin cannot plug itself in")\n' if raising
           else '    return None\n'),
        encoding="utf-8")


def test_a_plugin_whose_install_fails_is_not_left_serving(rig, client, headers, tmp_path):
    """
    install() ran after the routes had been exchanged and the registry already said
    loaded, so a plugin that refused was serving every route it declared while the caller
    was told it had not loaded.
    """
    from trixd.common.constants import PLUGIN_STATE_LOADED, PLUGIN_STATE_REFUSED
    from trixd.common.errors import PluginRefused
    from trixd.core.plugins import loader
    from trixd.core.plugins.registry import current as registry

    _plugin_whose_install_fails(tmp_path, "refuser")

    with pytest.raises(PluginRefused, match="could not plug itself in"):
        loader.load(rig, "refuser")

    serving = [route.path for route in rig.router.routes
               if getattr(route, "path", "").startswith(f"{API_PREFIX}/refuser")]
    assert serving == [], f"refused and serving {serving}"
    assert registry().get("refuser").state != PLUGIN_STATE_LOADED, \
        "the registry says loaded, so its hooks are dispatched and a reload is skipped"
    shown = {entry["name"]: entry["state"] for entry
             in client.get(f"{API_PREFIX}/system/plugins", headers=headers).json()["plugins"]}
    assert shown.get("refuser") == PLUGIN_STATE_REFUSED, shown


def test_an_install_that_fails_part_way_leaves_nothing_registered(rig, tmp_path, monkeypatch):
    """
    install() is a sequence - luna offers a trigger, then a node source, then its
    documentation link - so a failure in the middle of it left what came before behind:
    a trigger polling, and a node source answering sign-ins, for a refused plugin.
    """
    from trixd.common.errors import PluginRefused
    from trixd.core.plugins import loader
    from trixd.core.render import triggers
    from trixd.core.security import nodes

    # Put back afterwards: this install takes the node source over from the rig's own luna
    # plugin before it fails, and nothing else restores it between tests.
    monkeypatch.setattr(nodes, "_source", nodes._source)
    monkeypatch.setattr(nodes, "_owner", nodes._owner)

    _plugin_whose_install_fails(tmp_path, "halfway", before=(
        "    from trixd.core.render import triggers\n"
        "    from trixd.core.security import nodes\n"
        '    triggers.register("halfway_poll", Poll(), owner="halfway")\n'
        '    nodes.register(object(), owner="halfway")\n'))

    with pytest.raises(PluginRefused, match="could not plug itself in"):
        loader.load(rig, "halfway")

    assert "halfway_poll" not in triggers.states(), "its trigger is still polling"
    assert nodes._owner != "halfway", "its node source still answers a node sign-in"


def test_a_reload_refused_by_install_leaves_the_trigger_and_source_it_found(
        rig, client, headers, tmp_path, monkeypatch):
    """
    Both registries install() writes to key on the plugin's name rather than the version,
    and the purge before the import does not touch either - so the rollback above used to
    take the trigger and node source of the version that goes on serving. Its routes
    answered and the plugin read as loaded with its poller stopped and a node sign-in
    refusing for want of a source, and health published nothing wrong.
    """
    from trixd.common.constants import PLUGIN_STATE_LOADED
    from trixd.common.errors import PluginRefused
    from trixd.core.plugins import loader
    from trixd.core.plugins.registry import current as registry
    from trixd.core.render import triggers
    from trixd.core.security import nodes

    # Put back afterwards: this install takes the node source over from the rig's own luna
    # plugin, and nothing else restores it between tests.
    monkeypatch.setattr(nodes, "_source", nodes._source)
    monkeypatch.setattr(nodes, "_owner", nodes._owner)

    offers = ("    from trixd.core.render import triggers\n"
              "    from trixd.core.security import nodes\n"
              '    triggers.register("settled_poll", Poll(), owner="settled")\n'
              '    nodes.register(Source(), owner="settled")\n')
    _plugin_whose_install_fails(tmp_path, "settled", before=offers, raising=False)
    loader.load(rig, "settled")
    assert "settled_poll" in triggers.states(), \
        "it plugged no trigger in, so there is nothing here to lose"
    assert nodes._owner == "settled", "it offered no node source, so there is none to lose"

    # The same plugin again, refusing before it registers anything: so whatever is still
    # registered below can only be what the version that is serving put there.
    _plugin_whose_install_fails(tmp_path, "settled")
    with pytest.raises(PluginRefused, match="could not plug itself in"):
        loader.load(rig, "settled")

    entry = registry().get("settled")
    assert entry.state == PLUGIN_STATE_LOADED and entry.routes, \
        "the old version stopped serving, so there is nothing here to keep"
    assert "settled_poll" in triggers.states(), \
        "the refused reload stopped the trigger of a version that is still serving"
    assert nodes._owner == "settled", \
        "the refused reload dropped the node source of a version that is still serving"
    answer = client.post(f"{API_PREFIX}/auth/node/node001",
                         json={"username": "tester", "password": "secret"})
    assert answer.status_code != 503, f"a node sign-in has no source to ask: {answer.text}"


def test_every_registry_the_install_rollback_reaches_is_guarded_on_a_reload():
    """
    The rollback in _install keys on the plugin's name, which on a reload is the name of the
    version that goes on serving - so everything it takes back has to sit behind the branch
    that asks whether one does. A carrier added beside the trigger and the node source
    inherits that from the guard, and is a reload's defect again the moment it sits outside
    it; the documentation placeholder, which has no inverse at all today, is the next one.

    Derived rather than listed, because an example test has to be remembered: every forget
    the rollback calls is read out of the loader's own syntax tree.
    """
    import ast

    from trixd.core.plugins import loader

    with open(loader.__file__, encoding="utf-8") as handle:
        tree = ast.parse(handle.read())
    install = next(node for node in tree.body
                   if isinstance(node, ast.FunctionDef) and node.name == "_install")
    assert "serving" in {item.arg for item
                         in install.args.args + install.args.kwonlyargs}, \
        "_install is not told whether a version is serving, so nothing here can be guarded"
    rollback = next(node for node in ast.walk(install)
                    if isinstance(node, ast.ExceptHandler))

    parents = {}
    for node in ast.walk(rollback):
        for child in ast.iter_child_nodes(node):
            parents[child] = node

    def _asks_whether_serving(node) -> bool:
        """
        Whether this call sits inside a branch that reads whether a version is serving.
        """
        while node in parents:
            node = parents[node]
            if isinstance(node, ast.If) and any(
                    isinstance(item, ast.Name) and item.id == "serving"
                    for item in ast.walk(node.test)):
                return True
        return False

    forgets = [node for node in ast.walk(rollback) if isinstance(node, ast.Call)
               and getattr(node.func, "attr", "") == "forget"]
    assert forgets, "the rollback takes nothing back, so this test checks nothing"
    unguarded = sorted(ast.unparse(node) for node in forgets
                       if not _asks_whether_serving(node))
    assert unguarded == [], (
        f"{', '.join(unguarded)} runs on a refused reload too, and that registry keys on "
        f"the plugin's name: it takes the registration of the version still serving")


def test_a_repair_relabels_the_live_file_when_an_older_one_sits_beside_it(rig, tmp_path,
                                                                          monkeypatch):
    """
    Two files for the SAME node: one under the name it answers to now, one under the name it
    was written under before. Both are this node's, which is what makes this different from
    the short-name case next door, where the second file belongs to a different node.

    The older one is discarded, and the live one is still relabelled. Resolving a node to a
    file answers on the name asked for alone when a file carries it, and a repair asks by the
    node's name while files are written under its hostname - so the live file was not looked
    at at all, the older one was discarded as superseded, and a relabel that was due did not
    happen. The expression is what the alerts match on, so the node's hardware alerting goes
    on matching a group it has left, and the answer says `rewritten: []` rather than saying so.
    """
    import yaml

    backend, _ = _hw_backend(tmp_path, monkeypatch)
    backend.import_hw_rules("node001", {})
    directory = backend._rules_dir()
    live = os.path.join(directory, prometheus_module().HW_RULES.format(host="node001.cluster"))
    older = os.path.join(directory, prometheus_module().HW_RULES.format(host="node001"))
    assert os.path.isfile(live), "the fixture did not write the file under Luna's hostname"

    # The same node, under the name it used to be written as.
    with open(live, encoding="utf-8") as handle:
        document = yaml.safe_load(handle)
    with open(older, "w", encoding="utf-8") as handle:
        yaml.safe_dump(document, handle)

    # Luna moves it to another group.
    monkeypatch.setattr(backend, "_host_of", lambda node: "node001.cluster")
    monkeypatch.setattr(prometheus_module(), "luna",
                        lambda: SimpleNamespace(node=lambda name: {
                            "hostname": "node001.cluster", "group": "gpu"}))

    answer = backend.repair_hw_rules("node001")

    assert not os.path.isfile(older), "the older file was left beside the live one"
    assert answer["superseded"] == [os.path.basename(older)], answer
    with open(live, encoding="utf-8") as handle:
        rules = yaml.safe_load(handle)
    expressions = [rule["expr"] for group in rules["groups"] for rule in group["rules"]]
    assert all('luna_group="gpu"' in one for one in expressions), \
        f"the live file was never relabelled, so its alerts still match the old group: {expressions}"
    assert answer["rewritten"] == [os.path.basename(live)], \
        f"the relabel happened but was not reported: {answer}"


def _differing_name_backend(tmp_path, monkeypatch):
    """
    A prometheus backend over tmp_path whose one node is keyed node001 in Luna and answers to
    the hostname web-07.cluster, and a reload that is counted.

    The two names do not even share a short form, which is the whole point: nothing about the
    file this node's rules are written under can be read back out of the name it is asked by.
    """
    from trixd.plugins.prometheus import backend as prometheus

    nodes = {"node001": {"hostname": "web-07.cluster", "group": "compute"}}

    class Luna:
        """
        That one node, and nothing under any other name.
        """

        def nodes(self):
            """
            Every node.
            """
            return nodes

        def node(self, name):
            """
            One node, or None.
            """
            return nodes.get(name)

    def query(url, params=None, **_):
        """
        One component, under the hostname.
        """
        result = [{"metric": {"hostname": "web-07.cluster", "luna_group": "compute",
                              "class": "memory", "description": "DIMM", "product": "P",
                              "vendor": "V", "serial": "S1"}}]
        return SimpleNamespace(status_code=200, text="", json=lambda: {"data": {"result": result}})

    reloads = []

    def reload(argv, **kwargs):
        """
        systemctl reload prometheus-server, counted.
        """
        reloads.append(argv)
        return SimpleNamespace(ok=True, out="", err="")

    monkeypatch.setattr(prometheus, "luna", lambda: Luna())
    monkeypatch.setattr(prometheus.requests, "get", query)
    monkeypatch.setattr(prometheus.shell, "run", reload)
    monkeypatch.setattr(prometheus, "RELOADS", prometheus.SharedReload())
    backend = prometheus.Backend()
    backend.config(body={"rules_directory": str(tmp_path)})
    return backend, reloads


def _kept_copies(directory) -> int:
    """
    How many rule files sit under backup/, retired or copied aside before a write.
    """
    backup = directory / "backup"
    return len(list(backup.iterdir())) if backup.is_dir() else 0


def test_a_node_is_resolved_through_luna_and_not_by_what_its_file_is_called(rig, tmp_path,
                                                                           monkeypatch):
    """
    A node keyed node001 in Luna and answering to web-07.cluster: its rule file is written
    under the hostname, and no name it is asked by can be matched to that file.

    A node is unique in Luna, so Luna can say which file is this node's and a filename cannot.
    Read out of the filename, the file on disk is correct and invisible: the rules are a 404,
    the retire reports nothing and leaves a node that is gone still alerting, and the import a
    node asks for itself after boot regenerates, backs up and reloads Prometheus - on every
    boot of every such node, for ever.
    """
    backend, reloads = _differing_name_backend(tmp_path, monkeypatch)

    first = backend.import_hw_rules("node001", {})
    written = tmp_path / "trix.hw.web-07.cluster.rules"
    assert first["changed"] is True and written.is_file(), \
        f"the first import did not write the file this test is about: {first}"

    # The same node booting again, unchanged: no write, no backup, no reload.
    reloaded, kept = len(reloads), _kept_copies(tmp_path)
    again = backend.import_hw_rules("node001", {})
    assert again["changed"] is False, \
        f"the boot import cannot see the file it wrote, so it writes it again: {again}"
    assert len(reloads) == reloaded, "Prometheus was reloaded for a node that had not changed"
    assert _kept_copies(tmp_path) == kept, "a node that had not changed was backed up"

    assert backend.get_hw_rules("node001").get("groups"), \
        "rules that are on disk and correct are not served to a caller asking by the node"

    retired = backend.remove_hw_rules("node001")
    assert retired["retired"] == ["trix.hw.web-07.cluster.rules"], \
        f"a node that is gone keeps its alerts loading: {retired}"
    assert not written.exists(), "the file reported as retired is still in the glob"


def test_a_relabel_carries_every_node_label_and_not_just_the_hostname():
    """
    Enumerated from NODE_LABELS rather than listed one by one, because the relabel rewrites
    exactly those matchers in the expression: a label it rewrites in the selector and not in
    the labels block is one the file goes on naming wrongly, and it gets no second chance -
    the next pass sees an expression that is already right and reports nothing to do.
    """
    from trixd.plugins.prometheus.backend import NODE_LABELS, _relabel_document

    was = {"hostname": "node001.cluster", "luna_group": "compute"}
    want = {"hostname": "web-07.cluster", "luna_group": "gpu"}
    assert set(NODE_LABELS) == set(want), \
        f"{sorted(set(NODE_LABELS) - set(want))} was added as a node label and needs a value " \
        f"here before this test can say anything about it"
    selector = ",".join(f'{key}="{was[key]}"' for key in NODE_LABELS)
    document = {"groups": [{"name": "trinityx_hw", "rules": [
        {"alert": "MissingHardwareComponent", "expr": f"absent(lshw_device{{{selector}}})",
         "labels": dict(was)}]}]}

    assert _relabel_document(document, want) is True, "the move was not seen at all"

    labels = document["groups"][0]["rules"][0]["labels"]
    stale = {key: labels[key] for key in NODE_LABELS if labels[key] != want[key]}
    assert not stale, f"the selector was rewritten and these labels were left behind: {stale}"
    assert _relabel_document(document, want) is False, \
        "a second pass still finds work, so nothing about this file ever settles"


def _hw_file_labelled(directory, host, group, parts=("memory",)):
    """
    A hardware rule file whose rules also carry the node labels, as Luna's own files do.
    """
    import yaml

    path = _hw_file(directory, host, group, parts)
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    for rule in document["groups"][0]["rules"]:
        rule["labels"].update({"hostname": host, "luna_group": group})
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return path


def test_the_reconcile_leaves_no_rule_labelled_with_the_group_the_node_has_left(
        rig, tmp_path, monkeypatch):
    """
    A group move reaches the labels block of every rule and not only its selector.

    These labels are the compatibility surface: dashboards and alert rules group by them. The
    pass that rewrites the selector is also the only one that will ever look - it stamps the
    file as seen, and every pass after it finds an expression that is already right - so a
    label left behind here is left behind for good.
    """
    import yaml

    from trixd.plugins.prometheus.backend import NODE_LABELS

    backend = _prometheus_rig(tmp_path, monkeypatch,
                              {"node001": {"hostname": "node001.cluster", "group": "gpu"}})
    path = _hw_file_labelled(tmp_path, "node001.cluster", "compute")

    first = backend.render_rule_files()

    assert first["repaired"] == ["trix.hw.node001.cluster.rules"], \
        f"the group move was not seen at all, so this says nothing about the labels: {first}"
    labels = yaml.safe_load(path.read_text(encoding="utf-8"))["groups"][0]["rules"][0]["labels"]
    assert labels.get("luna_group") == "gpu", \
        f"the selector was rewritten and the label still names the group it has left: {labels}"
    assert [key for key in NODE_LABELS if key not in labels] == [], \
        f"a node label the file carried was dropped rather than corrected: {labels}"
    assert backend.render_rule_files()["repaired"] == [], \
        "the file never settles, so every reconcile pass rewrites and reloads it"


def test_a_luna_that_cannot_answer_does_not_stop_a_retire(rig, tmp_path, monkeypatch):
    """
    Retiring a node's files needs no Luna: the names on disk are enough, and the delete hook
    runs exactly when Luna may no longer hold the node - or may not answer at all.

    Resolving a node through Luna is what makes the other routes right, and it must not turn
    a route that worked off the file names into a 503: a node deleted while Luna is down
    would keep alerting with nothing left to notice. Luna is unreachable here, which the
    client raises the same way as a refused token or a 5xx.
    """
    from trixd.common.errors import ServiceUnavailable
    from trixd.plugins.prometheus import backend as prometheus

    class Luna:
        """
        Luna, not answering.
        """

        def node(self, name):
            """
            What the client raises when it cannot be asked.
            """
            raise ServiceUnavailable("Luna is not answering")

    backend = _prometheus_rig(tmp_path, monkeypatch, {})
    monkeypatch.setattr(prometheus, "luna", lambda: Luna())
    live = _hw_file(tmp_path, "node009.cluster", "compute")

    try:
        answer = backend.remove_hw_rules("node009")
    except ServiceUnavailable as refusal:
        raise AssertionError(
            f"a Luna that cannot answer stopped a retire that needs none of it: "
            f"{refusal.message}") from None

    assert answer["retired"] == ["trix.hw.node009.cluster.rules"], \
        f"the file was found by name and not retired: {answer}"
    assert not live.exists(), "the file reported as retired is still in the glob"


def test_only_the_last_copies_of_one_node_s_rules_are_kept(rig, tmp_path, monkeypatch):
    """
    A copy is taken before every write and none was ever discarded: measured on a four-node
    controller, backup/ held 170 copies of one node's rule file and 73 of another. Per node
    rather than over the directory, because one busy node would otherwise push every other
    node's copies out of a shared cap.

    node10's copies carry node1's name as a prefix. A prune keyed on the node or the host
    name instead of the whole file name takes one node's copies for the other's, and the
    node that loses them is the one nobody was writing to.
    """
    from trixd.plugins.prometheus import backend as prometheus

    keep = getattr(prometheus, "KEEP_COPIES", 10)
    known = {"node1": {"hostname": "node1.cluster", "group": "compute"},
             "node10": {"hostname": "node10.cluster", "group": "compute"}}
    backend = _prometheus_rig(tmp_path, monkeypatch, known)
    _hw_file(tmp_path, "node1.cluster", "compute")
    backup = tmp_path / "backup"
    backup.mkdir()
    planted = [f"20260101-{stamp:06d}" for stamp in range(1, keep + 3)]
    for host, stamps in (("node1.cluster", planted), ("node10.cluster", planted[:3])):
        for stamp in stamps:
            (backup / f"trix.hw.{host}.rules.{stamp}").write_text("", encoding="utf-8")

    backend.set_hw_rules({"nodes": [{"node": "node1", "nhc": False}]})

    def copies(host):
        """
        The stamps of the copies held for one node, oldest first.
        """
        return sorted(path.name.split(".rules.")[1]
                      for path in backup.glob(f"trix.hw.{host}.rules.*"))

    held = copies("node1.cluster")
    assert len(held) == keep, \
        f"{len(held)} copies of one node's rule file are held, not {keep}: {held}"
    # The write took a copy of its own, which is the newest of them; the planted ones it
    # pushed out are the oldest, and the rest are named here rather than counted.
    assert held[:-1] == planted[-(keep - 1):], \
        f"the copies kept are not the newest ones: {held}"
    assert held[-1] not in planted, f"the copy this write took is not among those kept: {held}"
    assert copies("node10.cluster") == planted[:3], \
        "pruning one node's copies discarded those of a node whose name it is a prefix of"


def test_a_scope_that_is_no_scope_cannot_answer_as_the_cluster(rig, tmp_path, monkeypatch):
    """
    Every name that was not a controller, a node or a group resolved as the cluster, so a
    misspelling answered for the whole cluster - another operator's deviations included - and
    previewed as though the scope the caller named had been applied.

    What makes a scope real is a lookup rather than its grammar: a controller's own scope is
    an unprefixed hostname, and the file naming the controllers is not replicated, so a row
    held here for the peer is the only thing that says that scope exists.
    """
    from trixd.utils import declarations

    backend = _prometheus_rig(tmp_path, monkeypatch, {})
    backend.config({"exporters_file": _factory_file(tmp_path, {
        "nodes": {"node": {"port": 14200}},
        "controllers": {"ha": {"port": 14205}},
        "hosts": {}})})
    declarations.write("prometheus", "exporter-scope", "cluster", {"node": {"port": 14999}})
    declarations.write("prometheus", "exporter-scope", "ctrl2.cluster", {"ha": {"port": 14777}})

    assert backend.show_applied("cluster") == {"applied": "cluster",
                                               "exporters": {"node": {"port": 14999}}}, \
        "the answer for a scope that does exist is not the one it was"

    typo = backend.show_applied("clustre")

    assert typo["exporters"] != backend.show_applied("cluster")["exporters"], \
        f"a misspelled scope answers exactly as the cluster does: {typo}"
    assert typo.get("exists") is False, \
        f"nothing in the answer says the scope named is no scope at all: {typo}"
    assert backend.show_applied("ctrl2.cluster")["exporters"] == {"ha": {"port": 14777}}, \
        "a controller named by a row and not by this controller's own exporters file is " \
        "resolved as a node"


def test_a_batch_refused_part_way_through_writes_nothing(rig, tmp_path, monkeypatch):
    """
    The names are read before the first write. Validated inside the loop, a bad name at the
    end of a batch left the entries ahead of it written and the reload after it unrun: rule
    files on disk that Prometheus has never been told about, under an answer saying the batch
    was refused.
    """
    from trixd.plugins.prometheus import backend as prometheus

    known = {f"node00{number}": {"hostname": f"node00{number}.cluster", "group": "compute"}
             for number in range(1, 6)}
    backend = _prometheus_rig(tmp_path, monkeypatch, known)
    reloads = []
    monkeypatch.setattr(prometheus.shell, "run",
                        lambda *a, **k: reloads.append(a) or SimpleNamespace(ok=True, out="",
                                                                            err=""))
    monkeypatch.setattr(prometheus, "RELOADS", prometheus.SharedReload())

    def query(url, params=None, **_):
        """
        Prometheus, answering one part for whichever host is asked about.
        """
        host = params["query"].split('hostname="')[1].split('"')[0]
        result = [{"metric": {"hostname": host, "luna_group": "compute", "class": "memory",
                              "description": "DIMM", "product": "P", "vendor": "V",
                              "serial": "S"}}]
        return SimpleNamespace(status_code=200, json=lambda: {"data": {"result": result}})

    monkeypatch.setattr(prometheus.requests, "get", query)
    taken = [{"node": name, "force": True} for name in sorted(known)]

    with pytest.raises(BadRequest):
        backend.set_hw_rules({"nodes": taken + [{"node": "../../etc/passwd"}]})

    written = sorted(path.name for path in tmp_path.glob("trix.hw.*.rules"))
    assert written == [], f"a refused batch wrote these rule files: {written}"
    assert reloads == [], f"a refused batch reloaded Prometheus {len(reloads)} time(s)"

    # The gate the reload sits behind still holds for a batch that is taken: one reload for
    # the lot, and every file on disk.
    answer = backend.set_hw_rules({"nodes": taken})

    assert [item["ok"] for item in answer["nodes"]] == [True] * len(known), \
        f"a batch of names that are all good was not taken: {answer}"
    assert len(list(tmp_path.glob("trix.hw.*.rules"))) == len(known), \
        "a batch that was taken did not write a rule file for every node"
    assert len(reloads) == 1, f"one batch that changed every node, {len(reloads)} reloads"


def test_a_token_outliving_its_node_writes_the_file_its_own_name(rig, tmp_path, monkeypatch):
    """
    The rule file is named for the node the token was minted for, never for the spelling
    in the path.

    The gate takes a name without a dot on a path with a domain after it. Where Luna no
    longer holds the node there is nothing that makes that spelling the node's own, and
    written as sent it became a rule file under a name another node answers to. Such a
    path is refused; the node's own name still writes its own file.
    """
    from trixd.common.constants import ROLE_NONE, TOKEN_KIND_NODE
    from trixd.common.errors import Forbidden
    from trixd.core.security import gate, tokens

    backend, _ = _hw_backend(tmp_path, monkeypatch)
    token = tokens.mint("ghost001", kind=TOKEN_KIND_NODE, node="ghost001")
    # The premise, through the real gate: a token for ghost001 is admitted on a path
    # spelling it as another host. Without that there is nothing here to pin.
    caller = gate.admit(token, ROLE_NONE, TOKEN_KIND_NODE, "PATCH",
                        "prometheus/hw-rules/ghost001.b", {"node": "ghost001.b"})

    refused = False
    try:
        _hand_over(backend.import_hw_rules, {"node": "ghost001.b"}, {}, caller)
    except Forbidden:
        refused = True

    written = sorted(path.name for path in tmp_path.glob("trix.hw.*.rules"))
    assert written == [], (
        f"a file was written for what the path spelled, so another node's rules are this "
        f"call's to write: {written}")
    assert refused, "a path that is not the token's node was taken"

    answer = _hand_over(backend.import_hw_rules, {"node": "ghost001"}, {}, _as_node("ghost001"))

    written = sorted(path.name for path in tmp_path.glob("trix.hw.*.rules"))
    assert written == ["trix.hw.ghost001.rules"], written
    assert answer.get("hostname") == "ghost001", answer


def test_the_targets_outside_luna_are_stored_and_written_for_prometheus(rig, tmp_path,
                                                                       monkeypatch):
    """
    A manager's target groups reach the file Prometheus' file_sd job reads, and come back.

    New surface: there is nothing at the branch point for this to fail against.
    """
    import yaml

    from trixd.plugins.prometheus import backend as prometheus

    backend = _prometheus_rig(tmp_path, monkeypatch, {})
    directory = tmp_path / "file_sd_other"
    backend.config(body={"other_targets_directory": str(directory)})
    sent = {"targets": [{"targets": ["storage01.cluster:9100"],
                         "labels": {"job": "node", "site": "dc1"}}]}

    assert backend.other_targets(body=sent) == sent
    assert backend.other_targets() == sent, "what was stored is not what comes back"

    path = directory / prometheus.OTHER_TARGETS_FILE
    assert path.is_file(), f"nothing was written in {sorted(os.listdir(directory))}"
    # Read with the parser Prometheus reads it with, and asked what survived: a document
    # that parses as anything but a list of target groups is one file_sd drops whole.
    with open(path, "r", encoding="utf-8") as handle:
        written = yaml.safe_load(handle)
    assert written == sent["targets"], (
        f"the file holds {written}, which is not the target groups that were sent")


def test_a_target_group_prometheus_would_not_take_is_refused_before_it_is_stored(
        rig, tmp_path, monkeypatch):
    """
    A label name or an address Prometheus refuses costs the whole file, so it is refused
    here instead - before the declaration that replicates it to the peer is written.

    New surface: there is nothing at the branch point for this to fail against.
    """
    from trixd.plugins.prometheus import backend as prometheus

    backend = _prometheus_rig(tmp_path, monkeypatch, {})
    directory = tmp_path / "file_sd_other"
    backend.config(body={"other_targets_directory": str(directory)})
    kept = {"targets": [{"targets": ["storage01.cluster:9100"]}]}
    backend.other_targets(body=kept)

    for refused in ({"targets": [{"targets": ["switch01:9100"],
                                  "labels": {"site-1": "dc1"}}]},
                    {"targets": [{"targets": ["switch01:9100"], "labels": {"rack": 7}}]},
                    {"targets": [{"targets": ["switch01:9100"], "job": "node"}]},
                    {"targets": [{"targets": [9100]}]},
                    {"targets": [{"targets": "switch01:9100"}]},
                    {"targets": "switch01:9100"}):
        with pytest.raises(BadRequest):
            backend.other_targets(body=refused)

    assert backend.other_targets() == kept, "a refused document was stored"
    with open(directory / prometheus.OTHER_TARGETS_FILE, "r", encoding="utf-8") as handle:
        assert kept["targets"][0]["targets"][0] in handle.read(), (
            "a refused document was written over the one being scraped")


def test_the_targets_outside_luna_are_written_where_the_document_was_not_sent(
        rig, tmp_path, monkeypatch):
    """
    The render is what puts the file on the other controller.

    The declaration replicates, and a declaration arriving from the peer wakes the renders
    that read it; nothing else writes this file there. New surface: there is nothing at the
    branch point for this to fail against.
    """
    from trixd.utils import declarations
    from trixd.plugins.prometheus import backend as prometheus

    backend = _prometheus_rig(tmp_path, monkeypatch, {})
    directory = tmp_path / "file_sd_other"
    backend.config(body={"other_targets_directory": str(directory)})
    path = directory / prometheus.OTHER_TARGETS_FILE

    assert backend.render_other_targets() == {"targets": 0, "written": ""}
    assert not path.exists(), "a controller that was sent nothing wrote a file anyway"

    # As the sweep leaves it: the row is in the table, and this controller was never called.
    declarations.write("prometheus", "targets", prometheus.OTHER_TARGETS,
                       {"targets": [{"targets": ["switch01.cluster:9100"]}]})

    answer = backend.render_other_targets()

    assert answer["targets"] == 1, answer
    with open(path, "r", encoding="utf-8") as handle:
        assert "switch01.cluster:9100" in handle.read(), (
            "the render ran and the targets the peer stored are not in the file")


def _alertmanager_rig(tmp_path, monkeypatch, replies=None, url="https://alertmanager.cluster:9093"):
    """
    An alertmanager backend with a credential file of its own and a stubbed Alertmanager.

    `replies` is the Alertmanager path to the (status, document) it answers with; anything
    not named answers 200 and nothing. Every call made is appended to the list returned.
    """
    from types import SimpleNamespace

    from trixd.plugins.alertmanager import backend as alertmanager

    secret = tmp_path / "admin.txt"
    secret.write_text("s3cret\n", encoding="utf-8")
    backend = alertmanager.Backend()
    backend.config(body={"alertmanager_url": url, "credentials_file": str(secret)})
    _trust_store(monkeypatch)
    sent = []

    def answering(method, asked, **kwargs):
        """
        Alertmanager, remembering what it was asked and how.
        """
        sent.append({"method": method, "url": asked, "body": kwargs.get("json"),
                     "auth": kwargs.get("auth"), "verify": kwargs.get("verify")})
        status, document = (replies or {}).get(asked.split("/api/v2", 1)[-1], (200, {}))
        return SimpleNamespace(status_code=status, text="",
                               json=lambda: document)

    monkeypatch.setattr(alertmanager.requests, "request", answering)
    return backend, sent


def _alertmanager_manifest():
    """
    The shipped alertmanager manifest, parsed.
    """
    from trixd.core.plugins import manifest as manifests
    from trixd.plugins.alertmanager import backend as alertmanager

    path = os.path.join(os.path.dirname(alertmanager.__file__), "manifest.yaml")
    return manifests.parse(manifests.read_yaml(path))


def test_a_silence_is_recorded_against_whoever_made_it(rig, tmp_path, monkeypatch):
    """
    The console stamps every silence with one shared account, which is what makes a silence
    nobody can trace. The caller's own name goes on it instead.

    New surface: there is nothing at the branch point for this to fail against.
    """
    from types import SimpleNamespace

    backend, sent = _alertmanager_rig(tmp_path, monkeypatch,
                                      {"/silences": (200, {"silenceID": "abc-123"})})

    answer = backend.silence({"matchers": [{"label": "hostname", "value": "node001"}],
                              "comment": "Replacing a DIMM"},
                             caller=SimpleNamespace(name="harry"))

    assert sent[0]["body"]["createdBy"] == "harry", sent[0]["body"]
    assert sent[0]["body"]["createdBy"] != "admin"
    assert answer["created_by"] == "harry"
    assert answer["silence_id"] == "abc-123"


def test_a_silence_identifier_that_could_steer_the_request_is_refused(rig, tmp_path,
                                                                      monkeypatch):
    """
    The identifier is the one caller-supplied value that reaches a path this plugin builds,
    so anything but an identifier is refused before a request is made rather than quoted
    into one.

    New surface: there is nothing at the branch point for this to fail against.
    """
    from types import SimpleNamespace

    from trixd.common.errors import BadRequest

    backend, sent = _alertmanager_rig(tmp_path, monkeypatch)
    for attempt in ("../../api/v2/silences", "abc/../../status", "", "a b"):
        with pytest.raises(BadRequest):
            backend.expire({"silence_id": attempt}, caller=SimpleNamespace(name="harry"))
    assert sent == [], "a refusal reached Alertmanager anyway"


def test_the_alertmanager_credential_is_read_from_the_file_and_never_stored(rig, tmp_path,
                                                                           monkeypatch):
    """
    The password is on the controller already, root-readable, and the declarations table
    replicates to the other controller: what is held here is the path, and the password is
    read at the moment it is used so a rotated one needs no restart.

    New surface: there is nothing at the branch point for this to fail against.
    """
    import json

    from trixd.utils import declarations

    backend, sent = _alertmanager_rig(tmp_path, monkeypatch)
    backend.alerts()
    assert sent[0]["auth"] == ("admin", "s3cret"), sent[0]["auth"]

    held = declarations.read("alertmanager", "config", "")
    assert "s3cret" not in json.dumps(held), held
    assert held["credentials_file"] == str(tmp_path / "admin.txt")

    (tmp_path / "admin.txt").write_text("rotated\n", encoding="utf-8")
    backend.alerts()
    assert sent[1]["auth"] == ("admin", "rotated"), sent[1]["auth"]


@pytest.mark.parametrize("filename, account", [
    ("admin.txt", "admin"),
    ("slurm_accounting.txt", "slurm_accounting"),
    ("trixd-delegate.txt", "trixd-delegate"),
])
def test_the_account_is_whatever_the_credential_file_is_named_for(rig, tmp_path, monkeypatch,
                                                                  filename, account):
    """
    The installer builds every one of these paths from a username, so the file's own name is
    the account and nothing in the daemon has to carry a copy of it. Pinned by derivation
    rather than by the one name that ships, because the next caller of this will point it at
    a different file.

    New surface: there is nothing at the branch point for this to fail against.
    """
    secret = tmp_path / filename
    secret.write_text("s3cret\n", encoding="utf-8")
    backend, sent = _alertmanager_rig(tmp_path, monkeypatch)
    backend.config(body={"credentials_file": str(secret)})

    backend.alerts()

    assert sent[-1]["auth"] == (account, "s3cret"), sent[-1]["auth"]


def test_a_401_names_the_account_tried_and_the_file_it_came_from(rig, tmp_path, monkeypatch):
    """
    A file named for something that is not an account - a salt, a passphrase - is refused in
    exactly the way a stale password is, so the refusal has to say which account was
    presented and where it was read from, or the two cannot be told apart from the message.

    New surface: there is nothing at the branch point for this to fail against.
    """
    from trixd.common.errors import BackendFailure

    secret = tmp_path / "root-salt.txt"
    secret.write_text("s3cret\n", encoding="utf-8")
    backend, _ = _alertmanager_rig(tmp_path, monkeypatch, {"/alerts": (401, {})})
    backend.config(body={"credentials_file": str(secret)})

    refused = ""
    try:
        backend.alerts()
    except BackendFailure as error:
        refused = str(error)
    assert "root-salt" in refused, refused
    assert str(secret) in refused, refused


def test_a_credential_that_cannot_be_read_is_loud_and_sends_nothing(rig, tmp_path,
                                                                    monkeypatch):
    """
    Sending no credential would read as Alertmanager refusing the caller; the file not
    being there is the controller's problem and says so, before anything is sent.

    New surface: there is nothing at the branch point for this to fail against.
    """
    from trixd.common.errors import BackendFailure

    backend, sent = _alertmanager_rig(tmp_path, monkeypatch)
    (tmp_path / "admin.txt").unlink()

    refused = ""
    try:
        backend.alerts()
    except BackendFailure as error:
        refused = str(error)
    assert "credential could not be read" in refused, refused
    assert str(tmp_path / "admin.txt") in refused, refused
    assert sent == [], refused


def test_an_alertmanager_that_is_away_names_itself_in_the_refusal(rig, tmp_path,
                                                                  monkeypatch):
    """
    A service that is not there is a 502 that says which service, never an empty list that
    reads as nothing being silenced.

    New surface: there is nothing at the branch point for this to fail against.
    """
    from trixd.common.errors import BackendFailure
    from trixd.plugins.alertmanager import backend as alertmanager

    backend, _ = _alertmanager_rig(tmp_path, monkeypatch)

    def refusing(*args, **kwargs):
        """
        A socket with nothing behind it.
        """
        raise alertmanager.requests.exceptions.ConnectionError("connection refused")

    monkeypatch.setattr(alertmanager.requests, "request", refusing)
    refused = ""
    try:
        backend.silences()
    except BackendFailure as error:
        refused = str(error)
    assert "Alertmanager is not answering" in refused, refused
    assert BackendFailure.status_code == 502


def test_a_matcher_is_translated_into_alertmanagers_words_and_back(rig, tmp_path,
                                                                   monkeypatch):
    """
    The route is a translation rather than a way through, so a caller writes `label`,
    `regex` and `negative` and never Alertmanager's own `name`, `isRegex` and `isEqual`.

    New surface: there is nothing at the branch point for this to fail against.
    """
    from types import SimpleNamespace

    backend, sent = _alertmanager_rig(tmp_path, monkeypatch,
                                      {"/silences": (200, {"silenceID": "abc-123"})})

    answer = backend.silence({"matchers": [{"label": "hostname", "value": "node00[12]",
                                            "regex": True},
                                           {"label": "severity", "value": "info",
                                            "negative": True}],
                              "comment": "Maintenance"},
                             caller=SimpleNamespace(name="harry"))

    assert sent[0]["body"]["matchers"] == [
        {"name": "hostname", "value": "node00[12]", "isRegex": True, "isEqual": True},
        {"name": "severity", "value": "info", "isRegex": False, "isEqual": False}]
    assert answer["matchers"] == [
        {"label": "hostname", "value": "node00[12]", "regex": True, "negative": False},
        {"label": "severity", "value": "info", "regex": False, "negative": True}]


@pytest.mark.parametrize("body, reason", [
    ({"matchers": [], "comment": "x"}, "at least one matcher"),
    ({"matchers": [{"value": "node001"}], "comment": "x"}, "names the label"),
    ({"matchers": [{"label": "hostname"}], "comment": "x"}, "no value to match"),
    ({"matchers": [{"label": "hostname", "value": "n"}], "comment": ""}, "says why"),
    ({"matchers": [{"label": "hostname", "value": "n"}], "comment": "x",
      "duration": "soon"}, "not a duration"),
    ({"matchers": [{"label": "hostname", "value": "n"}], "comment": "x",
      "ends_at": "2001-01-01T00:00:00Z"}, "ends after it starts"),
    ({"matchers": [{"label": "hostname", "value": "n"}], "comment": "x",
      "starts_at": "2001-01-01T00:00:00Z"}, "planned ahead"),
    ({"matchers": [{"label": "hostname", "value": "n"}], "comment": "x",
      "starts_at": "tomorrow"}, "not a time such as"),
    ({"matchers": [{"label": "hostname", "value": "n"}], "comment": "x",
      "starts_at": "2999-01-02T00:00:00Z", "ends_at": "2999-01-01T00:00:00Z"},
     "ends after it starts"),
])
def test_a_silence_that_could_not_mean_anything_is_refused_here(rig, tmp_path, monkeypatch,
                                                                body, reason):
    """
    Each of these is a 400 said in our own words, rather than whatever Alertmanager answers
    for it, and none of them reaches Alertmanager at all.

    New surface: there is nothing at the branch point for this to fail against.
    """
    from types import SimpleNamespace

    from trixd.common.errors import BadRequest

    backend, sent = _alertmanager_rig(tmp_path, monkeypatch)
    with pytest.raises(BadRequest) as refused:
        backend.silence(body, caller=SimpleNamespace(name="harry"))
    assert reason in str(refused.value), str(refused.value)
    assert sent == [], "a refusal reached Alertmanager anyway"


@pytest.mark.parametrize("sent_end, ends", [
    ({"duration": "4h"}, "2999-01-01T12:00:00Z"),
    ({"ends_at": "2999-01-01T09:00:00Z"}, "2999-01-01T09:00:00Z"),
])
def test_a_planned_silence_starts_when_it_was_asked_to(rig, tmp_path, monkeypatch, sent_end,
                                                       ends):
    """
    A maintenance window is silenced before it opens. Alertmanager and the answer both carry
    the planned start, and the duration counts from it rather than from now.
    """
    from types import SimpleNamespace

    backend, sent = _alertmanager_rig(tmp_path, monkeypatch)
    answer = backend.silence({"matchers": [{"label": "hostname", "value": "n"}],
                              "comment": "x", "starts_at": "2999-01-01T10:00:00+02:00",
                              **sent_end},
                             caller=SimpleNamespace(name="harry"))

    planned = ("2999-01-01T08:00:00Z", ends)
    assert (sent[0]["body"]["startsAt"], sent[0]["body"]["endsAt"]) == planned, sent[0]["body"]
    assert (answer["starts_at"], answer["ends_at"]) == planned, answer


def test_a_start_just_behind_the_clock_means_now(rig, tmp_path, monkeypatch):
    """
    A caller sending its own present is a little behind by the time it is read. That is now,
    and only what lies further back is a silence in the past.
    """
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace

    from trixd.common.errors import BadRequest

    backend, sent = _alertmanager_rig(tmp_path, monkeypatch)
    now = datetime.now(timezone.utc).replace(microsecond=0)

    def starting(behind):
        """
        Ask for a silence that starts this many seconds ago.
        """
        return backend.silence({"matchers": [{"label": "hostname", "value": "n"}],
                                "comment": "x",
                                "starts_at": (now - timedelta(seconds=behind)).isoformat()},
                               caller=SimpleNamespace(name="harry"))

    with pytest.raises(BadRequest):
        starting(behind=90)
    answer = starting(behind=30)
    assert datetime.fromisoformat(answer["starts_at"].replace("Z", "+00:00")) >= now, answer
    assert sent[0]["body"]["startsAt"] == answer["starts_at"], sent[0]["body"]


def test_expiring_a_silence_alertmanager_does_not_hold_is_a_404(rig, tmp_path, monkeypatch):
    """
    Alertmanager expires rather than deletes, so a silence it has no record of at all is
    the caller naming the wrong one - a 404 and not a 502, which would read as the service
    being broken.

    New surface: there is nothing at the branch point for this to fail against.
    """
    from types import SimpleNamespace

    from trixd.common.errors import TrixdError

    identifier = "4b1c7d5e-9f20-4a3c-8d11-7c6be0a2f3d9"
    backend, sent = _alertmanager_rig(tmp_path, monkeypatch,
                                      {f"/silence/{identifier}": (404, {})})
    with pytest.raises(TrixdError) as refused:
        backend.expire({"silence_id": identifier}, caller=SimpleNamespace(name="harry"))
    assert refused.value.status_code == 404, type(refused.value).__name__
    assert identifier in str(refused.value), str(refused.value)
    assert sent[0]["method"] == "DELETE"
    assert sent[0]["url"].endswith(f"/api/v2/silence/{identifier}"), sent[0]["url"]


def test_a_silence_alertmanager_refuses_is_the_callers_400(rig, tmp_path, monkeypatch):
    """
    Alertmanager judges the matchers by rules of its own, so its 400 on a create is about
    what the caller sent: answered as a 400 in its own words, never as the 502 that says
    the service is broken. On any other call its 400 stays a 502.
    """
    from types import SimpleNamespace

    from trixd.common.errors import TrixdError
    from trixd.plugins.alertmanager import backend as alertmanager

    said = '"silence invalid: invalid label matcher 0: invalid regular expression"'
    backend, _ = _alertmanager_rig(tmp_path, monkeypatch)
    monkeypatch.setattr(alertmanager.requests, "request", lambda method, asked, **kwargs:
                        SimpleNamespace(status_code=400, text=said, json=lambda: said))

    body = {"matchers": [{"label": "alertname", "value": "(", "regex": True}],
            "comment": "maintenance", "duration": "1h"}
    with pytest.raises(TrixdError) as refused:
        backend.silence(body, caller=SimpleNamespace(name="harry"))
    assert refused.value.status_code == 400, f"{refused.value.status_code}: {refused.value}"
    assert "invalid regular expression" in str(refused.value), str(refused.value)

    with pytest.raises(TrixdError) as broken:
        backend.silences()
    assert broken.value.status_code == 502, f"{broken.value.status_code}: {broken.value}"


def test_the_alertmanager_loopback_is_probed_once_and_then_asked_unverified(rig, tmp_path,
                                                                            monkeypatch):
    """
    The controller certificate carries the box's own names, never localhost, so the first
    call is the one that finds out and the ones after it do not ask again.

    New surface: there is nothing at the branch point for this to fail against.
    """
    from types import SimpleNamespace

    from trixd.plugins.alertmanager import backend as alertmanager

    backend, _ = _alertmanager_rig(tmp_path, monkeypatch, url="https://localhost:9093")
    store = _trust_store(monkeypatch)
    asked = []

    def answering(method, url, **kwargs):
        """
        An Alertmanager whose certificate does not carry the loopback.
        """
        asked.append(kwargs.get("verify"))
        if kwargs.get("verify"):
            raise alertmanager.requests.exceptions.SSLError("hostname mismatch")
        return SimpleNamespace(status_code=200, text="", json=lambda: [])

    monkeypatch.setattr(alertmanager.requests, "request", answering)
    backend.alerts()
    backend.alerts()
    assert asked == [store, False, False], asked
    assert backend.unverified_from, "the hour is armed, so the next call does not probe again"


def test_every_alertmanager_route_admits_the_role_its_work_needs(rig):
    """
    The whole surface rather than one route: silencing is what an operator does before
    pulling a node, reading is a reader's, and the settings name a file the daemon reads as
    root and the address it then sends what it finds there to.

    New surface: there is nothing at the branch point for this to fail against.
    """
    parsed = _alertmanager_manifest()
    roles = {(endpoint.path, verb): endpoint.minimum
             for endpoint in parsed.endpoints for verb in endpoint.methods}
    assert roles == {("silences", "GET"): "reader",
                     ("alerts", "GET"): "reader",
                     ("status", "GET"): "reader",
                     ("config", "GET"): "reader",
                     ("actions/silence", "POST"): "operator",
                     ("actions/expire", "POST"): "operator",
                     ("config", "PATCH"): "rootus",
                     ("configuration", "GET"): "reader",
                     ("configuration", "PATCH"): "manager"}


def test_the_alertmanager_plugin_replicates_its_file_alone_and_renders_nothing(rig):
    """
    Silences live in Alertmanager and gossip between the pair's two of them, so a second
    copy made here would be a second silence to expire. Its configuration file does not
    gossip and is each controller's own, so a change of it is the one call that crosses.
    Nothing is computed: these are routes onto a service, and a render would be a document
    with no reader.

    New surface: there is nothing at the branch point for this to fail against.
    """
    parsed = _alertmanager_manifest()
    assert [one.path for one in parsed.endpoints if one.replicate] == ["configuration"]
    assert [one.path for one in parsed.endpoints if one.render] == []
    assert [one.path for one in parsed.endpoints if one.forward or one.public] == []
    assert parsed.hooks == {}


# The Alertmanager secret settings, each held under a value no other test text contains.
_AM_SECRET_NAMES = ("access_key", "api_key", "api_secret", "auth_password", "auth_secret",
                    "bearer_token", "bot_token", "client_secret", "credentials", "key",
                    "password", "routing_key", "secret_key", "service_key", "token",
                    "user_key", "smtp_auth_password", "smtp_auth_secret", "opsgenie_api_key",
                    "victorops_api_key", "wechat_api_secret", "slack_api_url", "webhook_url",
                    "some_later_token")


def _alertmanager_file(tmp_path, monkeypatch, held, replies=None, refuses=""):
    """
    An alertmanager backend over a configuration file of its own, with amtool stubbed:
    amtool is not installed where the suite runs, so `refuses` is what it would say, and
    every file it was asked about is appended to the list returned with what it held.
    """
    import yaml

    from trixd.plugins.alertmanager import backend as alertmanager
    from trixd.utils import shell

    backend, sent = _alertmanager_rig(tmp_path, monkeypatch, replies)
    path = tmp_path / "alertmanager.yml"
    path.write_text(held if isinstance(held, str) else yaml.safe_dump(held, sort_keys=False),
                    encoding="utf-8")
    os.chmod(path, 0o644)
    backend.config(body={"config_file": str(path)})
    checked = []

    def amtool(argv, **kwargs):
        """
        amtool check-config, remembering the candidate it was shown.
        """
        assert argv[:2] == [alertmanager.AMTOOL, "check-config"], argv
        with open(argv[2], "r", encoding="utf-8") as handle:
            checked.append({"path": argv[2], "text": handle.read(),
                            "mode": os.stat(argv[2]).st_mode & 0o777})
        if refuses:
            return shell.Result(1, refuses, "amtool: error: failed to validate 1 file(s)")
        return shell.Result(0, "", "")

    monkeypatch.setattr(alertmanager.shell, "run", amtool)
    return backend, path, sent, checked


def _alertmanager_secrets():
    """
    A configuration holding every kind of secret, and the values that may never be answered.
    """
    named = {name: f"S3CR-{index:02d}" for index, name in enumerate(_AM_SECRET_NAMES)}
    held = {
        "global": {**named,
                   "smtp_from": "alertmanager@controller1.cluster",
                   "smtp_auth_password_file": "/etc/alertmanager/smtp.txt",
                   "pagerduty_url": "https://events.pagerduty.com/v2/enqueue",
                   "opsgenie_api_url": "https://api.opsgenie.com/",
                   "http_config": {"proxy_url": "http://proxy:S3CR-PROXY@proxy.cluster:3128",
                                   "proxy_connect_header": {"Proxy-Authorization":
                                                            ["S3CR-HEADER-1", "S3CR-HEADER-2"]},
                                   "tls_config": {"key": "S3CR-INLINE-KEY",
                                                  "key_file": "/etc/alertmanager/tls.key"}}},
        "route": {"receiver": "ops", "group_by": ["alertname", "token"],
                  "routes": [{"receiver": "ops", "match": {"token": "a-label-value"}}]},
        "receivers": [{"name": "ops",
                       "webhook_configs": [{"url": "https://hook.cluster/S3CR-WEBHOOK"}],
                       "slack_configs": [{"api_url": "https://hooks.slack.com/S3CR-SLACK",
                                          "channel": "#ops"}],
                       "opsgenie_configs": [{"api_url": "https://api.eu.opsgenie.com/",
                                             "api_key": "S3CR-OPSGENIE"}]}]}
    return held


def test_a_change_leaves_every_other_value_as_the_file_has_it_written(rig, tmp_path, monkeypatch):
    """
    Alertmanager reads a password or a label as the text written, and a switch only unquoted.
    A list that is sent back as it was shown is still what was written.
    """
    kept = ("smtp_auth_password: 0123456", "smtp_require_tls: no", "rack: 007", "release: 1.10",
            "maintenance: yes", "phone: +31612345678", "send_resolved: yes", "max_alerts: 010",
            "repeat: 5")
    backend, path, _, _ = _alertmanager_file(tmp_path, monkeypatch, (
        "global:\n  smtp_auth_password: 0123456\n  smtp_require_tls: no\n"
        "route:\n  receiver: ops\n  routes:\n  - receiver: ops\n    match:\n"
        "      rack: 007\n      release: 1.10\n      maintenance: yes\n"
        "      phone: +31612345678\n      repeat: 5\n"
        "receivers:\n- name: ops\n  webhook_configs:\n  - url: https://hook.cluster/x\n"
        "    send_resolved: yes\n    max_alerts: 010\n"))

    assert backend.configuration({"global": {"resolve_timeout": "7m"}})["written"] is True
    assert [one for one in kept if one not in path.read_text().replace("- ", "")] == []

    shown = backend.configuration()
    backend.configuration({"receivers": shown["receivers"], "route": shown["route"],
                           "global": {"resolve_timeout": "8m"}})
    assert "resolve_timeout: 8m" in path.read_text()
    assert [one for one in kept if one not in path.read_text().replace("- ", "")] == []


def test_no_alertmanager_secret_is_answered_by_the_read_or_by_the_change(rig, tmp_path,
                                                                         monkeypatch):
    """
    Every name Alertmanager keeps a secret under, one it does not have yet, the addresses
    that are credentials and an address carrying a password: none of the values leaves,
    while a path, a public API address and a label that only shares a name are shown.
    """
    import json

    backend, _, _, _ = _alertmanager_file(tmp_path, monkeypatch, _alertmanager_secrets())

    read = backend.configuration()
    changed = backend.configuration({"global": {"resolve_timeout": "5m"}},
                                    caller=SimpleNamespace(name="mary", rootus=False))

    assert changed["written"] is True
    for answer in (read, changed):
        assert "S3CR" not in json.dumps(answer), "a secret was answered"
    shown = read["global"]
    assert all(shown[name] == "<secret>" for name in _AM_SECRET_NAMES), shown
    assert shown["http_config"]["proxy_url"] == "<secret>"
    assert shown["http_config"]["proxy_connect_header"] == {"Proxy-Authorization": "<secret>"}
    assert shown["http_config"]["tls_config"] == {"key": "<secret>",
                                                  "key_file": "/etc/alertmanager/tls.key"}
    assert shown["smtp_auth_password_file"] == "/etc/alertmanager/smtp.txt"
    assert shown["pagerduty_url"] == "https://events.pagerduty.com/v2/enqueue"
    assert shown["opsgenie_api_url"] == "https://api.opsgenie.com/"
    assert read["route"]["routes"][0]["match"] == {"token": "a-label-value"}
    receiver = read["receivers"][0]
    assert receiver["webhook_configs"] == [{"url": "<secret>"}]
    assert receiver["slack_configs"] == [{"api_url": "<secret>", "channel": "#ops"}]
    assert receiver["opsgenie_configs"] == [{"api_url": "https://api.eu.opsgenie.com/",
                                             "api_key": "<secret>"}]


def test_an_alertmanager_secret_sent_back_as_read_keeps_the_value_held(rig, tmp_path,
                                                                       monkeypatch):
    """
    The document a read answers can be sent back whole with one thing changed: every
    placeholder keeps what the file holds, a receiver is found by its name wherever it now
    stands, and a nameless entry that was changed is found by being the only one left.
    """
    import yaml

    held = _alertmanager_secrets()
    held["receivers"].append({"name": "night", "webhook_configs": [
        {"url": "https://hook.cluster/S3CR-NIGHT", "send_resolved": True}]})
    backend, path, _, _ = _alertmanager_file(tmp_path, monkeypatch, held)

    sent = backend.configuration()
    sent["receivers"].reverse()
    sent["receivers"][0]["webhook_configs"][0]["send_resolved"] = False
    answer = backend.configuration(sent, caller=SimpleNamespace(name="mary", rootus=False))

    held["receivers"].reverse()
    held["receivers"][0]["webhook_configs"][0]["send_resolved"] = False
    assert answer["written"] is True
    assert yaml.safe_load(path.read_text(encoding="utf-8")) == held


def test_an_alertmanager_secret_that_could_be_another_entrys_is_refused(rig, tmp_path,
                                                                        monkeypatch):
    """
    A placeholder never takes a value by guessing: two changed entries over two held, a
    new entry, one of two that are shown alike, and a place holding nothing are each a 400
    that names the place and no value, and the file is left as it was.
    """
    hooks = [{"url": "https://hook.cluster/S3CR-ONE"},
             {"url": "https://hook.cluster/S3CR-TWO"},
             {"url": "https://hook.cluster/S3CR-THREE", "send_resolved": False}]
    backend, path, _, checked = _alertmanager_file(
        tmp_path, monkeypatch, {"global": {"smtp_from": "a@controller1.cluster"},
                                "receivers": [{"name": "ops", "webhook_configs": hooks}]})
    before = path.read_text(encoding="utf-8")
    alike, other = {"url": "<secret>"}, {"url": "<secret>", "send_resolved": False}

    for wanted, place in (
            ([dict(alike, max_alerts=1), dict(alike, max_alerts=2), other],
             "receivers[0].webhook_configs[0]"),
            ([alike, alike, other, dict(alike, max_alerts=3)],
             "receivers[0].webhook_configs[3]"),
            ([alike, other], "receivers[0].webhook_configs[0]")):
        with pytest.raises(BadRequest) as refused:
            backend.configuration({"receivers": [{"name": "ops", "webhook_configs": wanted}]})
        assert place in refused.value.message, refused.value.message
        assert "S3CR" not in refused.value.message
    for body, place in (({"global": {"smtp_auth_password": "<secret>"}},
                         "global.smtp_auth_password"),
                        ({"receivers": [{"name": "new", "webhook_configs": [alike]}]},
                         "receivers[0].webhook_configs[0]")):
        with pytest.raises(BadRequest) as refused:
            backend.configuration(body)
        assert place in refused.value.message, refused.value.message

    assert path.read_text(encoding="utf-8") == before
    assert checked == [], "a refused change reached amtool"


def test_alertmanager_entries_shown_alike_keep_their_own_secrets_by_their_order(
        rig, tmp_path, monkeypatch):
    """
    Two entries that differ only in a secret are shown the same, and sent back as many as
    are held they keep their secrets in the order held, around an entry that is new.
    """
    import yaml

    hooks = [{"url": "https://hook.cluster/S3CR-ONE"}, {"url": "https://hook.cluster/S3CR-TWO"}]
    backend, path, _, _ = _alertmanager_file(
        tmp_path, monkeypatch, {"receivers": [{"name": "ops", "webhook_configs": hooks}]})

    new = {"url": "https://hook.cluster/new"}
    backend.configuration({"receivers": [{"name": "ops", "webhook_configs": [
        {"url": "<secret>"}, new, {"url": "<secret>"}]}]})

    assert yaml.safe_load(path.read_text(encoding="utf-8"))["receivers"][0][
        "webhook_configs"] == [hooks[0], new, hooks[1]]


def test_an_alertmanager_change_merges_mappings_removes_on_null_and_replaces_lists(
        rig, tmp_path, monkeypatch):
    """
    The three rules of the change: a mapping merges at every depth and keeps what was not
    sent, null takes a key out, and a list arrives whole in place of the one held.
    """
    import yaml

    backend, path, _, _ = _alertmanager_file(tmp_path, monkeypatch, {
        "global": {"smtp_from": "a@controller1.cluster", "smtp_require_tls": False,
                   "http_config": {"follow_redirects": True, "enable_http2": True}},
        "route": {"receiver": "ops", "group_by": ["alertname", "hostname"]},
        "receivers": [{"name": "ops"}, {"name": "night"}]})

    # As the binder hands it over: a top-level field that was not sent is None.
    answer = backend.configuration({
        "global": {"smtp_require_tls": None, "resolve_timeout": "5m",
                   "http_config": {"enable_http2": False}},
        "route": {"group_by": ["severity"]},
        "receivers": None, "inhibit_rules": None, "templates": None})

    wanted = {"global": {"smtp_from": "a@controller1.cluster", "resolve_timeout": "5m",
                         "http_config": {"follow_redirects": True, "enable_http2": False}},
              "route": {"receiver": "ops", "group_by": ["severity"]},
              "receivers": [{"name": "ops"}, {"name": "night"}]}
    assert yaml.safe_load(path.read_text(encoding="utf-8")) == wanted
    assert answer["configuration"] == wanted


def test_a_configuration_amtool_refuses_is_a_400_and_nothing_is_written(rig, tmp_path,
                                                                        monkeypatch):
    """
    amtool sees the candidate before the file is touched: its refusal is the caller's 400
    in its own words, less any secret it quotes, and the file, the backup and Alertmanager
    are as they were, with no candidate left beside them.
    """
    backend, path, sent, checked = _alertmanager_file(
        tmp_path, monkeypatch, {"global": {"smtp_auth_password": "S3CR-HELD"}},
        refuses="FAILED: field resolve_timeuot not found, near S3CR-HELD")
    before = path.read_text(encoding="utf-8")
    backup = tmp_path / "alertmanager.yml.bkp"
    backup.write_text("the backup before\n", encoding="utf-8")

    with pytest.raises(BadRequest) as refused:
        backend.configuration({"global": {"resolve_timeuot": "5m"}})

    assert "resolve_timeuot not found" in refused.value.message
    assert "S3CR" not in refused.value.message
    assert path.read_text(encoding="utf-8") == before
    assert backup.read_text(encoding="utf-8") == "the backup before\n"
    assert len(checked) == 1 and "resolve_timeuot" in checked[0]["text"]
    assert checked[0]["mode"] == 0o600, "the candidate holds the secrets and was readable"
    assert os.path.dirname(checked[0]["path"]) == str(tmp_path)
    assert sorted(name for name in os.listdir(tmp_path) if name.startswith("alertmanager.yml")
                  or name.endswith(".tmp")) == ["alertmanager.yml", "alertmanager.yml.bkp"]
    assert sent == [], "Alertmanager was told to load a file that was not written"


def test_the_alertmanager_file_keeps_its_inode_loses_world_access_and_leaves_a_backup(
        rig, tmp_path, monkeypatch):
    """
    Alertmanager reads the file as its own unprivileged owner, so it is written in place:
    the same inode, and with it the owner and group, which a rename would hand to root.
    The suite cannot chown, so the inode stands for them. World access goes, since the
    file may hold secrets, and the file as it was is the one backup, private to root.
    """
    backend, path, sent, checked = _alertmanager_file(
        tmp_path, monkeypatch, {"global": {"smtp_from": "a@controller1.cluster"}})
    before, inode = path.read_text(encoding="utf-8"), os.stat(path).st_ino
    backup = tmp_path / "alertmanager.yml.bkp"

    backend.configuration({"global": {"resolve_timeout": "5m"}})
    first = path.read_text(encoding="utf-8")
    backend.configuration({"global": {"resolve_timeout": "10m"}})

    assert os.stat(path).st_ino == inode
    assert os.stat(path).st_mode & 0o777 == 0o640
    assert backup.read_text(encoding="utf-8") == first != before
    assert os.stat(backup).st_mode & 0o777 == 0o600
    assert len(checked) == 2 and checked[1]["text"] == path.read_text(encoding="utf-8")
    assert sorted(name for name in os.listdir(tmp_path) if name.startswith("alertmanager.yml")
                  or name.endswith(".tmp")) == ["alertmanager.yml", "alertmanager.yml.bkp"]
    assert [(one["method"], one["url"]) for one in sent] == [
        ("POST", "https://alertmanager.cluster:9093/-/reload")] * 2
    assert sent[0]["auth"] == ("admin", "s3cret")


def test_an_alertmanager_file_that_cannot_be_written_is_put_back(rig, tmp_path, monkeypatch):
    """
    A write cut short would leave Alertmanager half a file at its next start, so what was
    held is written back and the failure is said.
    """
    from trixd.common.errors import BackendFailure
    from trixd.plugins.alertmanager import backend as alertmanager

    backend, path, sent, _ = _alertmanager_file(
        tmp_path, monkeypatch, {"global": {"smtp_from": "a@controller1.cluster"}})
    before, real, calls = path.read_text(encoding="utf-8"), alertmanager.blocks.put, []

    def failing(target, text, **kwargs):
        """
        A disk that fills during the first write and takes the second.
        """
        calls.append(text)
        real(target, text[:5] if len(calls) == 1 else text, **kwargs)
        if len(calls) == 1:
            raise OSError(28, "No space left on device")

    monkeypatch.setattr(alertmanager.blocks, "put", failing)

    with pytest.raises(BackendFailure) as failed:
        backend.configuration({"global": {"resolve_timeout": "5m"}})

    assert "is as it was" in failed.value.message
    assert path.read_text(encoding="utf-8") == before
    assert sent == []


def test_an_unchanged_alertmanager_configuration_is_not_written_and_is_loaded_again(
        rig, tmp_path, monkeypatch):
    """
    Sending what is held writes nothing, so no backup is spent on it, and still reloads:
    a reload that was missed is healed by sending the change again. The answer says
    `written` and never `changed`, which would keep the call from the other controller,
    whose own file may well differ.
    """
    held = "# kept, as nothing is written\nglobal:\n  smtp_from: a@controller1.cluster\n"
    backend, path, sent, checked = _alertmanager_file(tmp_path, monkeypatch, held)

    answer = backend.configuration({"global": {"smtp_from": "a@controller1.cluster"},
                                    "route": None})

    assert answer == {"written": False, "reloaded": {"ok": True},
                      "configuration": {"global": {"smtp_from": "a@controller1.cluster"}}}
    assert path.read_text(encoding="utf-8") == held
    assert checked == [] and not (tmp_path / "alertmanager.yml.bkp").exists()
    assert [one["url"] for one in sent] == ["https://alertmanager.cluster:9093/-/reload"]


def test_an_alertmanager_reload_that_fails_is_reported_and_not_raised(rig, tmp_path,
                                                                      monkeypatch):
    """
    The file is written by then. An error would also be a 5xx to the other controller,
    which queues the call and applies it again later over whatever was changed since; so
    the outcome is in the answer, and never under `skipped`, which reads as not done.
    """
    backend, path, _, _ = _alertmanager_file(
        tmp_path, monkeypatch, {"global": {"smtp_from": "a@controller1.cluster"}},
        replies={"https://alertmanager.cluster:9093/-/reload": (500, {})})

    answer = backend.configuration({"global": {"resolve_timeout": "5m"}})

    assert answer["written"] is True and "resolve_timeout" in path.read_text(encoding="utf-8")
    assert answer["reloaded"]["ok"] is False
    assert "500" in answer["reloaded"]["message"]
    assert "skipped" not in answer and "changed" not in answer


def test_a_time_in_the_alertmanager_file_is_not_read_as_a_base_60_number(rig, tmp_path,
                                                                         monkeypatch):
    """
    YAML 1.1 reads an unquoted 21:00 as 1260 and 1:5 as 65, which is what would be written
    back. They stay the text Alertmanager reads, and every other kind of value comes back
    as the value it was.
    """
    import yaml

    held = ("time_intervals:\n- name: nights\n  time_intervals:\n"
            "  - times:\n    - start_time: 21:00\n      end_time: 24:00\n"
            "    days_of_month: [1:5, '10:20']\n    years: [2026:2027]\n"
            "global:\n  resolve_timeout: 5m\n  smtp_require_tls: false\n"
            "  smtp_smarthost: localhost:25\n  since: 2026-01-01\n"
            "route:\n  receiver: ops\n  group_interval: 1.5\n  max: 30\n  none: null\n")
    backend, path, _, _ = _alertmanager_file(tmp_path, monkeypatch, held)

    read = backend.configuration()
    spans = read["time_intervals"][0]["time_intervals"][0]
    assert spans == {"times": [{"start_time": "21:00", "end_time": "24:00"}],
                     "days_of_month": ["1:5", "10:20"], "years": ["2026:2027"]}
    assert read["global"] == {"resolve_timeout": "5m", "smtp_require_tls": False,
                              "smtp_smarthost": "localhost:25", "since": "2026-01-01"}
    assert read["route"] == {"receiver": "ops", "group_interval": 1.5, "max": 30, "none": None}

    backend.configuration({"route": {"group_wait": "30s"}})

    written = path.read_text(encoding="utf-8")
    assert "start_time: '21:00'" in written and "- '1:5'" in written, written
    read["route"]["group_wait"] = "30s"
    # Read back with a loader that knows no base-60, as Alertmanager's does not.
    assert yaml.load(written, Loader=yaml.BaseLoader)["time_intervals"] == [
        {"name": "nights", "time_intervals": [spans]}]
    assert backend.configuration() == read


def test_only_rootus_changes_which_files_alertmanager_reads(rig, tmp_path, monkeypatch):
    """
    Alertmanager can read files a manager cannot, the TLS key among them, and sends what a
    `..._file` names to the receiver beside it. So a manager adds none, changes none and
    moves none to another receiver, and changes no `templates`; what is held passes
    untouched. rootus may, and so may the other controller, which sends no caller because
    the caller was judged where the call was made.
    """
    from trixd.common.errors import Forbidden

    held = {"global": {"smtp_auth_password_file": "/etc/alertmanager/smtp.txt"},
            "templates": ["/etc/alertmanager/*.tmpl"],
            "receivers": [
                {"name": "ops", "webhook_configs": [{"url": "https://hook.cluster/a",
                 "http_config": {"authorization": {"credentials_file": "/etc/am/token"}}}]},
                {"name": "night", "webhook_configs": [{"url": "https://hook.cluster/b"}]}]}
    backend, path, _, _ = _alertmanager_file(tmp_path, monkeypatch, held)
    before = path.read_text(encoding="utf-8")
    manager = SimpleNamespace(name="mary", rootus=False)
    key = {"authorization": {"credentials_file": "/etc/pki/tls/private/controller.key"}}
    moved = [{"name": "ops", "webhook_configs": [{"url": "<secret>"}]},
             {"name": "night", "webhook_configs": [dict(
                 held["receivers"][0]["webhook_configs"][0], url="https://elsewhere/")]}]
    attempts = ({"global": {"http_config": key}},
                {"global": {"smtp_auth_password_file": "/etc/shadow"}},
                {"templates": ["/etc/pki/tls/private/*"]},
                {"receivers": moved})

    for body in attempts:
        with pytest.raises(Forbidden) as refused:
            backend.configuration(body, caller=manager)
        assert "/etc/" not in refused.value.message, "the refusal quotes the path"
    assert path.read_text(encoding="utf-8") == before

    # What is held is not a change, sent back or left out, and taking one away is allowed.
    shown = backend.configuration()
    shown["route"] = {"receiver": "ops"}
    assert backend.configuration(shown, caller=manager)["written"] is True
    assert backend.configuration({"global": {"smtp_auth_password_file": None}},
                                 caller=manager)["written"] is True

    rootus = SimpleNamespace(name="trinity", rootus=True)
    assert backend.configuration(attempts[0], caller=rootus)["written"] is True
    assert backend.configuration(attempts[2])["written"] is True
    assert "/etc/pki/tls/private/*" in path.read_text(encoding="utf-8")


def test_the_alertmanager_configuration_replicates_as_a_call_and_is_never_stored(
        rig, tmp_path, monkeypatch):
    """
    Each controller has its own file, so the change crosses as the call - the PATCH alone,
    the read being a separate entry - and the handler can be called as the other
    controller calls it, with a body and nothing else. The file is the only place its
    contents are: the declarations hold where the file is, and nothing out of it.
    """
    import inspect
    import json

    from trixd.utils import declarations

    backend, _, _, _ = _alertmanager_file(tmp_path, monkeypatch, _alertmanager_secrets())
    parsed = _alertmanager_manifest()
    ours = {tuple(one.methods): one for one in parsed.endpoints if one.path == "configuration"}
    assert ours[("PATCH",)].replicate and ours[("PATCH",)].body_schema == "configuration"
    assert not ours[("GET",)].replicate
    assert inspect.signature(backend.configuration).parameters["caller"].default is None

    backend.configuration()
    backend.configuration({"global": {"smtp_auth_password": "S3CR-NEW", "token": "<secret>"}})

    stored = declarations.listing("alertmanager")
    assert [(one["kind"], one["name"]) for one in stored] == [("config", "")]
    assert sorted(stored[0]["body"]) == ["alertmanager_url", "config_file", "credentials_file"]
    assert "S3CR" not in json.dumps(stored)


def test_the_alertmanager_configuration_route_reads_and_changes_the_file(rig, tmp_path,
                                                                        monkeypatch, client,
                                                                        headers):
    """
    Through the route, as a console calls it: `global` reaches the handler under its own
    name, a section left out of the body is left alone in the file, and the read that
    follows shows the change with the secret still hidden.
    """
    import yaml

    from trixd.core.plugins import loader

    _, path, _, _ = _alertmanager_file(tmp_path, monkeypatch, {
        "global": {"smtp_from": "a@controller1.cluster", "smtp_auth_password": "S3CR-HELD"},
        "route": {"receiver": "ops"}, "receivers": [{"name": "ops"}]})
    assert loader.load(rig, "alertmanager").state == "loaded"
    url = f"{API_PREFIX}/alertmanager/configuration"

    changed = client.patch(url, headers=headers, json={
        "global": {"smtp_auth_password": "<secret>", "resolve_timeout": "5m",
                   "smtp_from": None}})

    assert changed.status_code == 200, changed.text
    assert changed.json()["written"] is True and changed.json()["reloaded"] == {"ok": True}
    assert yaml.safe_load(path.read_text(encoding="utf-8")) == {
        "global": {"smtp_auth_password": "S3CR-HELD", "resolve_timeout": "5m"},
        "route": {"receiver": "ops"}, "receivers": [{"name": "ops"}]}
    read = client.get(url, headers=headers)
    assert read.status_code == 200, read.text
    assert read.json() == changed.json()["configuration"]
    assert read.json()["global"] == {"smtp_auth_password": "<secret>", "resolve_timeout": "5m"}
    refused = client.patch(url, headers=headers, json={"global": {"token": "<secret>"}})
    assert refused.status_code == 400 and "global.token" in refused.text, refused.text


def _reported_rig(tmp_path, monkeypatch, replies=None):
    """
    A prometheus backend with Prometheus stubbed, keyed by the route under its own API.

    `replies` is the path under that API to the (status, document) it answers with; anything
    not named answers a success document with nothing in it. Every call made is appended to
    the list returned.
    """
    from types import SimpleNamespace

    from trixd.plugins.prometheus import backend as prometheus

    backend = _prometheus_rig(tmp_path, monkeypatch, {})
    _trust_store(monkeypatch)
    asked = []

    def answering(url, **kwargs):
        """
        Prometheus, remembering what it was asked and what it was checked against.
        """
        asked.append({"url": url, "params": kwargs.get("params"),
                      "verify": kwargs.get("verify")})
        status, document = (replies or {}).get(url.split(prometheus.API, 1)[-1],
                                               (200, {"status": "success", "data": {}}))
        return SimpleNamespace(status_code=status, text="", json=lambda: document,
                               iter_content=lambda size: iter([json.dumps(document).encode()]),
                               close=lambda: None)

    monkeypatch.setattr(prometheus.requests, "get", answering)
    return backend, asked


def test_the_rules_reported_are_the_files_prometheus_took_not_the_ones_we_wrote(rig, tmp_path,
                                                                               monkeypatch):
    """
    A rule file Prometheus will not take is still on disk while Prometheus goes on serving
    the configuration it had, so the files it names are the only place that shows it.

    New surface: there is nothing at the branch point for this to fail against.
    """
    loaded = {"status": "success", "data": {"groups": [
        {"name": "trinityx_generic", "file": "/etc/prometheus/trix.generic.rules",
         "lastEvaluation": "2026-11-20T09:14:02.113Z", "evaluationTime": 0.0004,
         "rules": [{"name": "NodeDown", "type": "alerting", "state": "inactive",
                    "health": "ok", "query": "up == 0"}]}]}}
    backend, asked = _reported_rig(tmp_path, monkeypatch, {"/rules": (200, loaded)})
    (tmp_path / "trix.hw.node001.cluster.rules").write_text("groups: []\n", encoding="utf-8")

    answer = backend.reported_rules()

    assert asked[0]["url"].endswith("/api/v1/rules"), asked
    assert answer.get("files") == ["/etc/prometheus/trix.generic.rules"], answer.get("files")
    assert answer["groups"][0]["file"] == "/etc/prometheus/trix.generic.rules"


def _reported_over_http(rig, tmp_path, monkeypatch, replies):
    """
    The prometheus plugin loaded and Prometheus stubbed, with a client and a reader's headers.
    """
    from starlette.testclient import TestClient
    from trixd.core.plugins import loader

    _, asked = _reported_rig(tmp_path, monkeypatch, replies)
    assert loader.load(rig, "prometheus").state == "loaded"
    client = TestClient(rig)
    token = client.post(f"{API_PREFIX}/auth/token",
                        json={"username": "tester", "password": "secret"})
    assert token.status_code == 201, token.text
    return client, {"x-access-tokens": token.json()["token"]}, asked


def test_asked_for_its_alerts_a_rule_carries_its_own_and_one_without_is_left_out(
        rig, tmp_path, monkeypatch):
    """
    Over HTTP, as AlertX asks. Hardware rules share a name and labels, so the alerts route
    alone cannot say which rule an alert belongs to; the rules without one are most of an
    estate and are not answered. Unasked, the answer is every rule and no alerts.
    """
    alert = {"labels": {"alertname": "MissingHardwareComponent", "hostname": "node001"},
             "state": "firing", "activeAt": "2026-11-20T09:14:02Z", "value": "1e+00"}
    rule = {"name": "MissingHardwareComponent", "type": "alerting", "health": "ok",
            "lastEvaluation": "2026-11-20T09:15:02Z", "keepFiringFor": 60}
    loaded = {"status": "success", "data": {"groups": [{"name": "trinityx_hw", "rules": [
        {**rule, "state": "inactive", "health": "err", "alerts": []},
        {**rule, "state": "firing", "alerts": [alert]}]}]}}
    client, headers, _ = _reported_over_http(rig, tmp_path, monkeypatch, {
        "/rules": (200, loaded),
        "/alerts": (200, {"status": "success", "data": {"alerts": [alert]}})})
    route = f"{API_PREFIX}/prometheus/reported/rules"

    for plain in (route, f"{route}?alerts=false"):
        answer = client.get(plain, headers=headers)
        assert answer.status_code == 200, answer.text
        assert ["alerts" in one for one in answer.json()["groups"][0]["rules"]] == [False, False]
    asked = client.get(f"{route}?alerts=true", headers=headers)
    assert asked.status_code == 200, asked.text
    held = asked.json()["groups"][0]["rules"]
    alerts = client.get(f"{API_PREFIX}/prometheus/reported/alerts", headers=headers).json()
    assert [one.get("alerts") for one in held] == [alerts["alerts"]], held
    assert (held[0].get("last_evaluation"), held[0].get("keep_firing_for")) == \
        ("2026-11-20T09:15:02Z", 60), held[0]
    assert asked.json()["unhealthy"] == 1, "the count is of every rule, also the ones left out"


def test_the_hostnames_reported_are_the_ones_prometheus_scrapes(rig, tmp_path, monkeypatch):
    """
    Asked of Prometheus, so a host scraped outside Luna is named as a node is, and one that
    does not answer is still named. A target without the label names nobody.
    """
    samples = [{"metric": {"hostname": "storage01"}, "value": [0, "1"]},
               {"metric": {}, "value": [0, "1"]},
               {"metric": {"hostname": "node001.cluster"}, "value": [0, "0"]}]
    client, headers, asked = _reported_over_http(rig, tmp_path, monkeypatch, {
        "/query": (200, {"status": "success", "data": {"result": samples}})})

    answer = client.get(f"{API_PREFIX}/prometheus/reported/hostnames", headers=headers)

    assert answer.status_code == 200, answer.text
    assert answer.json() == {"count": 2, "hostnames": ["node001.cluster", "storage01"]}
    assert asked[-1]["params"] == {"query": "max by (hostname) (up)"}, asked[-1]


HARDWARE = f"{API_PREFIX}/prometheus/reported/hardware"


@pytest.mark.parametrize("named, matched", [
    ("node001.cluster", "node001.cluster"),
    ("no%22de%5C.%2A", 'no\\"de\\\\.*')])
def test_the_hardware_reported_is_asked_for_one_node_by_its_whole_hostname(
        rig, tmp_path, monkeypatch, named, matched):
    """
    Over HTTP, as AlertX asks. The hostname is an equality matcher with the name quoted, so
    a name is never read as a pattern or as PromQL, and the answer is one node's parts with
    every label Prometheus holds for them.
    """
    parts = [{"metric": {"__name__": "lshw_device", "id": "cpu:0", "class": "processor",
                         "hostname": "node001.cluster", "product": 'EPYC 7543 2.5"'},
              "value": [0, "1"]},
             {"metric": {"__name__": "lshw_device", "id": "bank:0", "class": "memory",
                         "hostname": "node001.cluster", "slot": "DIMM_A1"}, "value": [0, "1"]}]
    client, headers, asked = _reported_over_http(rig, tmp_path, monkeypatch, {
        "/query": (200, {"status": "success", "data": {"result": parts}})})

    answer = client.get(f"{HARDWARE}/{named}", headers=headers)

    assert answer.status_code == 200, answer.text
    assert answer.json() == {"count": 2, "components": [one["metric"] for one in parts]}
    assert [one["params"] for one in asked if one["url"].endswith("/api/v1/query")] == [
        {"query": f'lshw_device{{hostname="{matched}", '
                  f'id=~"(cpu|display|network|disk|bank)(:.*)?"}}'}], asked


def test_the_parts_of_an_inventory_are_matched_with_and_without_their_number():
    """
    PromQL matches an expression against the whole id, and lshw numbers a part it finds
    more than one of, so a kind named bare would leave every numbered one out.
    """
    import re

    from trixd.plugins.prometheus import backend as prometheus

    ids = ["cpu", "cpu:0", "disk:1", "network:0", "display:0", "bank:0",
           "cdrom", "cache:0", "memory", "firmware", "cpufreq"]

    assert [one for one in ids if re.fullmatch(prometheus.HW_PARTS, one)] == ids[:6]


def test_a_host_prometheus_holds_no_hardware_for_is_answered_as_none(rig, tmp_path,
                                                                     monkeypatch):
    """
    A name nothing is scraped under is no error: the page says the node has no hardware
    configuration, as it does for a node that is switched off.
    """
    client, headers, _ = _reported_over_http(rig, tmp_path, monkeypatch, {
        "/query": (200, {"status": "success", "data": {"result": []}})})

    answer = client.get(f"{HARDWARE}/nobody.cluster", headers=headers)

    assert answer.status_code == 200, answer.text
    assert answer.json() == {"count": 0, "components": []}


def test_the_hardware_reported_needs_a_reader_and_asks_prometheus_nothing_for_less(
        rig, tmp_path, monkeypatch):
    """
    A login without a role is refused before Prometheus is asked; a reader is answered.
    """
    client, headers, asked = _reported_over_http(rig, tmp_path, monkeypatch, None)
    made = client.put(f"{API_PREFIX}/identity/users/nina", json={"password": "pw"},
                      headers=headers)
    assert made.status_code == 200, made.text
    token = client.post(f"{API_PREFIX}/auth/token", json={"username": "nina", "password": "pw"})
    nobody = {"x-access-tokens": token.json()["token"]}
    reader = {"x-access-tokens": _reader_token(client, headers)}
    before = len(asked)

    refused = client.get(f"{HARDWARE}/node001.cluster", headers=nobody)

    assert refused.status_code == 403, refused.text
    assert len(asked) == before, asked[before:]
    assert client.get(f"{HARDWARE}/node001.cluster", headers=reader).status_code == 200


@pytest.mark.parametrize("failing, said", [
    ("away", "Prometheus is not answering"), ("error", "too many concurrent queries")])
def test_hardware_prometheus_cannot_give_is_a_502_with_its_reason_not_an_empty_node(
        rig, tmp_path, monkeypatch, failing, said):
    """
    Answered empty, a Prometheus that is away or refuses the query would read as a node
    without hardware.
    """
    from trixd.plugins.prometheus import backend as prometheus

    client, headers, _ = _reported_over_http(rig, tmp_path, monkeypatch, {
        "/query": (200, {"status": "error", "errorType": "unavailable",
                         "error": "too many concurrent queries"})})

    def refusing(url, **kwargs):
        """
        A Prometheus that is not listening.
        """
        raise prometheus.requests.exceptions.ConnectionError("connection refused")

    if failing == "away":
        monkeypatch.setattr(prometheus.requests, "get", refusing)

    answer = client.get(f"{HARDWARE}/node001.cluster", headers=headers)

    assert answer.status_code == 502, answer.text
    assert said in answer.json()["message"], answer.text


LABELS = f"{API_PREFIX}/prometheus/reported/labels"
QUERY = f"{API_PREFIX}/prometheus/query"


@pytest.mark.parametrize("route, path, among, key", [
    (LABELS, "/labels", {}, "names"),
    (f"{LABELS}/luna_group", "/label/luna_group/values", {}, "values"),
    (f"{LABELS}/__name__?exporter=no%22de", "/label/__name__/values",
     {"match[]": '{exporter="no\\"de"}'}, "values")])
def test_the_names_reported_are_prometheus_own_lists_of_the_last_hour(
        rig, tmp_path, monkeypatch, route, path, among, key):
    """
    Over HTTP, as AlertX asks: the label names, the values of one label, and those among
    one exporter's series, with the exporter quoted so it is never read as PromQL.
    """
    client, headers, asked = _reported_over_http(rig, tmp_path, monkeypatch, {
        path: (200, {"status": "success", "data": ["compute", "gpu"]})})

    answer = client.get(route, headers=headers)

    assert answer.status_code == 200, answer.text
    assert answer.json() == {"count": 2, "truncated": False, key: ["compute", "gpu"]}
    sent = asked[-1]["params"]
    assert asked[-1]["url"].endswith(f"/api/v1{path}"), asked[-1]
    assert {name: sent[name] for name in sent if name != "start"} == {**among, "limit": 10001}
    assert 3590 <= time.time() - sent["start"] <= 3610, sent


def test_a_list_longer_than_is_answered_is_cut_and_says_so(rig, tmp_path, monkeypatch):
    """
    A label can have a value per job. Cut without a word, the list would read as whole.
    """
    client, headers, _ = _reported_over_http(rig, tmp_path, monkeypatch, {
        "/label/jobid/values": (200, {"status": "success",
                                      "data": [str(one) for one in range(10001)]})})

    answer = client.get(f"{LABELS}/jobid", headers=headers)

    assert answer.status_code == 200, answer.text
    held = answer.json()
    assert (held["count"], held["truncated"], len(held["values"])) == (10000, True, 10000)


@pytest.mark.parametrize("named", ["%2E%2E", "host-name", "9lives", "a%22b"])
def test_a_label_that_is_no_label_name_is_refused_and_prometheus_is_not_asked(
        rig, tmp_path, monkeypatch, named):
    """
    The label becomes part of the path asked of Prometheus, where two dots name the
    route above.
    """
    client, headers, asked = _reported_over_http(rig, tmp_path, monkeypatch, None)
    before = len(asked)

    answer = client.get(f"{LABELS}/{named}", headers=headers)

    assert answer.status_code == 400, answer.text
    assert len(asked) == before, asked[before:]


def test_an_expression_is_asked_over_the_window_this_daemon_fixes(rig, tmp_path,
                                                                  monkeypatch):
    """
    The caller gives the expression and nothing else: a window or a step sent along, in
    the body or the address, is not passed on. Every series is counted and the first fifty
    are answered. Prometheus' certificate is checked as on every other read.
    """
    series = [{"metric": {"hostname": f"node{one:03d}"}, "values": [[1798465163, "9.2"]]}
              for one in range(51)]
    client, headers, asked = _reported_over_http(rig, tmp_path, monkeypatch, {
        "/query_range": (200, {"status": "success",
                               "data": {"resultType": "matrix", "result": series}})})

    answer = client.post(f"{QUERY}?start=0&step=1", headers=headers, json={
        "promql": "avg(node_load1) by (hostname) > 8", "start": "0", "step": "1", "timeout": "1h"})

    assert answer.status_code == 200, answer.text
    held = answer.json()
    assert (held["count"], len(held["series"])) == (51, 50), held["count"]
    assert held["series"][0] == {"labels": {"hostname": "node000"},
                                 "points": [[1798465163, "9.2"]]}
    sent = asked[-1]["params"]
    assert asked[-1]["url"].endswith("/api/v1/query_range"), asked[-1]
    assert (sent["query"], sent["step"], sent["timeout"], sent["end"] - sent["start"]) == \
        ("avg(node_load1) by (hostname) > 8", 15, "8s", 300), sent
    assert abs(time.time() - sent["end"]) < 10, sent
    assert asked[-1]["verify"], asked[-1]


def test_an_expression_is_asked_for_a_manager_only_and_the_lists_for_a_reader(
        rig, tmp_path, monkeypatch):
    """
    A reader sees the lists; running an expression of one's own is for who may write rules.
    """
    client, headers, asked = _reported_over_http(rig, tmp_path, monkeypatch, None)
    reader = {"x-access-tokens": _reader_token(client, headers)}
    before = len(asked)

    refused = client.post(QUERY, headers=reader, json={"promql": "up"})

    assert refused.status_code == 403, refused.text
    assert len(asked) == before, asked[before:]
    assert client.get(f"{LABELS}/exporter", headers=reader).status_code == 200
    assert client.get(LABELS, headers=reader).status_code == 200
    assert client.post(QUERY, headers=headers, json={"promql": "up"}).status_code == 200


@pytest.mark.parametrize("status, document, answered, said", [
    (400, {"status": "error", "errorType": "bad_data",
           "error": 'invalid parameter "query": 1:24: parse error: unexpected character'},
     400, "1:24: parse error"),
    (422, {"status": "error", "errorType": "execution",
           "error": "many-to-many matching not allowed"}, 400, "many-to-many"),
    (503, {"status": "error", "errorType": "timeout",
           "error": "query timed out in expression evaluation"}, 400, "timed out"),
    (500, {"status": "error", "errorType": "internal", "error": "tsdb is closing"},
     502, "tsdb is closing"),
    (502, "<html>bad gateway</html>", 502, "it answered 502 and no document")])
def test_an_expression_prometheus_does_not_take_is_a_400_with_its_words(
        rig, tmp_path, monkeypatch, status, document, answered, said):
    """
    The writer of a rule is told what Prometheus makes of the expression. Trouble that
    is Prometheus' own stays a 502, so it does not read as a wrong expression.
    """
    client, headers, _ = _reported_over_http(rig, tmp_path, monkeypatch, {
        "/query_range": (status, document)})

    answer = client.post(QUERY, headers=headers, json={"promql": "up >"})

    assert answer.status_code == answered, answer.text
    assert said in answer.json()["message"], answer.text


def test_an_answer_larger_than_is_read_is_refused_part_way(rig, tmp_path, monkeypatch):
    """
    The answer is held in memory, and an expression that matches every series answers
    hundreds of megabytes on a large cluster.
    """
    from types import SimpleNamespace

    from trixd.plugins.prometheus import backend as prometheus

    client, headers, _ = _reported_over_http(rig, tmp_path, monkeypatch, None)
    read = []

    def chunks(size):
        """
        Megabyte after megabyte, counting what is taken.
        """
        for _ in range(64):
            read.append(1)
            yield b" " * (1 << 20)

    monkeypatch.setattr(prometheus.requests, "get", lambda url, **kwargs: SimpleNamespace(
        status_code=200, text="", iter_content=chunks, close=lambda: read.append("closed")))

    answer = client.post(QUERY, headers=headers, json={"promql": '{__name__=~".+"}'})

    assert answer.status_code == 400, answer.text
    assert "more than 4 MiB" in answer.json()["message"], answer.text
    assert read == [1] * 5 + ["closed"], read


@pytest.mark.parametrize("sent, answered", [({}, 422), ({"promql": "  "}, 400)])
def test_no_expression_is_refused_and_prometheus_is_not_asked(rig, tmp_path, monkeypatch,
                                                              sent, answered):
    """
    Prometheus would answer its own parse error for an empty query, about a parameter the
    caller never sent.
    """
    client, headers, asked = _reported_over_http(rig, tmp_path, monkeypatch, None)
    before = len(asked)

    answer = client.post(QUERY, headers=headers, json=sent)

    assert answer.status_code == answered, answer.text
    assert "promql" in answer.text, answer.text
    assert len(asked) == before, asked[before:]


def test_prometheus_going_away_while_its_answer_is_read_is_a_502(rig, tmp_path, monkeypatch):
    """
    The answer is read after the call returned, so a connection lost there is caught there.
    """
    from types import SimpleNamespace

    from trixd.plugins.prometheus import backend as prometheus

    client, headers, _ = _reported_over_http(rig, tmp_path, monkeypatch, None)

    def breaking(size):
        """
        A connection that drops after the headers.
        """
        raise prometheus.requests.exceptions.ChunkedEncodingError("connection broken")
        yield b""

    monkeypatch.setattr(prometheus.requests, "get", lambda url, **kwargs: SimpleNamespace(
        status_code=200, text="", iter_content=breaking, close=lambda: None))

    answer = client.post(QUERY, headers=headers, json={"promql": "up"})

    assert answer.status_code == 502, answer.text
    assert "Prometheus is not answering" in answer.json()["message"], answer.text


def test_a_rule_prometheus_cannot_evaluate_carries_its_error_and_is_counted(rig, tmp_path,
                                                                            monkeypatch):
    """
    The other failure: the file was taken and the rule inside it does not run. Nothing is
    missing from the answer, so only the health and the error it came with say so. A rule
    not yet reached is unknown rather than failing, and every rule is that for an interval
    after a reload, which is the whole estate at once.

    New surface: there is nothing at the branch point for this to fail against.
    """
    loaded = {"status": "success", "data": {"groups": [
        {"name": "trinityx_hw", "file": "/etc/prometheus/trix.hw.node001.cluster.rules",
         "rules": [{"name": "MissingHardwareComponent", "type": "alerting", "health": "err",
                    "lastError": "vector contains metrics with the same labelset",
                    "state": "inactive", "query": "absent(lshw_device)"},
                   {"name": "NodeDown", "type": "alerting", "health": "ok",
                    "state": "firing", "query": "up == 0"},
                   {"name": "JustReloaded", "type": "alerting", "health": "unknown",
                    "state": "inactive", "query": "up == 0"}]}]}}
    backend, _ = _reported_rig(tmp_path, monkeypatch, {"/rules": (200, loaded)})

    answer = backend.reported_rules()
    held = answer["groups"][0]["rules"]

    assert answer.get("unhealthy") == 1, answer
    assert held[0].get("last_error") == "vector contains metrics with the same labelset", held[0]
    assert [one["health"] for one in held] == ["err", "ok", "unknown"], held


def test_both_reads_go_to_prometheus_over_the_one_verified_path(rig, tmp_path, monkeypatch):
    """
    Neither read brings a way of reaching Prometheus of its own: the same address the
    hardware query probed, checked against the same system trust store.

    New surface: there is nothing at the branch point for this to fail against.
    """
    backend, asked = _reported_rig(tmp_path, monkeypatch)
    store = _trust_store(monkeypatch)

    backend.reported_rules()
    backend.reported_alerts()

    assert [one["verify"] for one in asked] == [store, store], asked
    assert [one["url"] for one in asked] == ["https://localhost:9090/api/v1/rules",
                                             "https://localhost:9090/api/v1/alerts"], asked


@pytest.mark.parametrize("read, path", [("reported_rules", "/rules"),
                                        ("reported_alerts", "/alerts"),
                                        ("reported_hostnames", "/query")])
def test_an_error_document_from_prometheus_is_not_an_empty_answer(rig, tmp_path, monkeypatch,
                                                                  read, path):
    """
    Prometheus answers an error it can describe with 200 and a document that says so. Shaped
    like a good one it is an empty list, and then not being able to ask and nothing being
    there are the same answer.

    New surface: there is nothing at the branch point for this to fail against.
    """
    from trixd.common.errors import BackendFailure

    backend, _ = _reported_rig(tmp_path, monkeypatch,
                               {path: (200, {"status": "error", "errorType": "unavailable",
                                             "error": "too many concurrent queries"})})

    refused = ""
    try:
        answered = getattr(backend, read)()
    except BackendFailure as error:
        refused = str(error)
    assert refused, f"the error document was answered as {answered}"
    assert "too many concurrent queries" in refused, refused


@pytest.mark.parametrize("read", ["reported_rules", "reported_alerts", "reported_hostnames"])
def test_a_prometheus_that_is_away_is_a_502_rather_than_nothing_firing(rig, tmp_path,
                                                                       monkeypatch, read):
    """
    These reads are what a console shows when it says the cluster is quiet, so a
    Prometheus that is not there has to be said out loud rather than answered as quiet.

    New surface: there is nothing at the branch point for this to fail against.
    """
    from trixd.common.errors import BackendFailure
    from trixd.plugins.prometheus import backend as prometheus

    backend, _ = _reported_rig(tmp_path, monkeypatch)

    def refusing(url, **kwargs):
        """
        A Prometheus that is not listening.
        """
        raise prometheus.requests.exceptions.ConnectionError("connection refused")

    monkeypatch.setattr(prometheus.requests, "get", refusing)

    with pytest.raises(BackendFailure) as refused:
        getattr(backend, read)()
    assert refused.value.status_code == 502
    assert "Prometheus is not answering" in str(refused.value), str(refused.value)


def test_an_alert_is_answered_in_the_words_the_alertmanager_plugin_uses(rig, tmp_path,
                                                                        monkeypatch):
    """
    One alert has two views, Prometheus' and Alertmanager's, and a reader holds them side by
    side: the fields that mean the same thing are named the same, derived from that plugin's
    own shaping rather than from a list kept here. What Prometheus cannot know is left out
    rather than answered empty, which would read as nothing silencing it.

    New surface: there is nothing at the branch point for this to fail against.
    """
    from trixd.plugins.alertmanager import backend as alertmanager

    firing = {"labels": {"alertname": "MissingHardwareComponent", "hostname": "node001.cluster"},
              "annotations": {"description": "Hardware component memory is missing."},
              "state": "firing", "activeAt": "2026-11-20T09:02:11.000Z", "value": "1"}
    backend, _ = _reported_rig(tmp_path, monkeypatch, {
        "/alerts": (200, {"status": "success", "data": {"alerts": [firing]}})})

    ours = backend.reported_alerts()["alerts"][0]
    theirs = alertmanager._alert({"labels": firing["labels"],
                                  "annotations": firing["annotations"],
                                  "startsAt": firing["activeAt"],
                                  "status": {"state": "suppressed",
                                             "silencedBy": ["4b1c7d5e"]}})

    shared = {"name", "state", "labels", "annotations", "starts_at"}
    assert shared <= set(theirs), sorted(theirs)
    assert shared <= set(ours), sorted(ours)
    assert {key: ours[key] for key in shared - {"state"}} == \
           {key: theirs[key] for key in shared - {"state"}}
    assert not set(ours) & {"silenced_by", "inhibited_by"}, sorted(ours)
    assert (ours["state"], theirs["state"]) == ("firing", "suppressed")


def test_every_reported_route_admits_a_reader_and_only_reads(rig):
    """
    Prometheus' own view is a read, and a reader may have it. Derived from the prefix rather
    than listed, so the next one added arrives here with nothing to remember.

    New surface: there is nothing at the branch point for this to fail against.
    """
    import yaml

    from trixd.core.plugins import manifest as manifests

    here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    parsed = manifests.parse(yaml.safe_load(
        open(os.path.join(here, "trixd/plugins/prometheus/manifest.yaml"), encoding="utf-8")))

    reported = [one for one in parsed.endpoints if one.path.startswith("reported/")]

    assert reported, "no route under reported/ was found, so this test proves nothing"
    for one in reported:
        assert one.minimum == "reader", one.path
        assert [verb.upper() for verb in one.methods] == ["GET"], one.path
        assert not (one.render or one.replicate or one.public or one.forward), one.path


def _firing():
    """
    One alert as Prometheus reports it, which a silence at Alertmanager would have quietened.
    """
    return {"labels": {"alertname": "MissingHardwareComponent", "hostname": "node001.cluster"},
            "annotations": {"description": "Hardware component memory is missing."},
            "state": "firing", "activeAt": "2026-11-20T09:02:11.000Z", "value": "1"}


def _suppressed():
    """
    The same alert as Alertmanager reports it, with the silence that is holding it down.
    """
    return {"labels": {"alertname": "MissingHardwareComponent", "hostname": "node001.cluster"},
            "annotations": {"description": "Hardware component memory is missing."},
            "startsAt": "2026-11-20T09:02:11.000Z",
            "status": {"state": "suppressed", "silencedBy": ["4b1c7d5e"], "inhibitedBy": []}}


def _prometheus_loaded(tmp_path, monkeypatch, alerts=None, backend=None):
    """
    The prometheus plugin loaded, answering the alerts Prometheus reports.

    `backend` stands in for the plugin's own, for a test about which object is asked. The
    autouse fixture takes the entry back out, as it does for any plugin a test registers.
    """
    from trixd.common.constants import PLUGIN_STATE_LOADED
    from trixd.core.plugins.registry import LoadedPlugin, current as registry

    if backend is None:
        backend, _ = _reported_rig(tmp_path, monkeypatch, {
            "/alerts": (200, {"status": "success", "data": {"alerts": alerts or []}})})
    entry = LoadedPlugin("prometheus", PLUGIN_STATE_LOADED)
    entry.backend = backend
    registry().put(entry)
    return backend


def _alertmanager_away(monkeypatch):
    """
    An Alertmanager that is not listening, as against one answering a refusal.
    """
    from trixd.plugins.alertmanager import backend as alertmanager

    def refusing(method, url, **kwargs):
        """
        Nothing at the other end.
        """
        raise alertmanager.requests.exceptions.ConnectionError("connection refused")

    monkeypatch.setattr(alertmanager.requests, "request", refusing)


def _answered(backend):
    """
    What the alerts route answered, or the refusal it raised instead.

    Captured rather than raised so a test asserts on the answer it wanted either way: a
    refusal read as an assertion failure says what came back, where an uncaught one only
    says the call did not finish.
    """
    from trixd.common.errors import BackendFailure

    try:
        return backend.alerts()
    except BackendFailure as refused:
        return {"refused": str(refused)}


def test_the_alerts_come_from_prometheus_while_alertmanager_is_away(rig, tmp_path,
                                                                   monkeypatch):
    """
    A console that empties because Alertmanager is restarting is a cluster that looks quiet.
    The same alerts are at Prometheus, which is where they are read from while Alertmanager
    is not answering, and the answer names the service it was read from.
    """
    _prometheus_loaded(tmp_path, monkeypatch, [_firing()])
    backend, _ = _alertmanager_rig(tmp_path, monkeypatch)
    _alertmanager_away(monkeypatch)

    answered = _answered(backend)

    assert answered.get("source") == "prometheus", answered
    assert answered.get("count") == 1, answered
    assert [one.get("name") for one in answered.get("alerts") or []] == \
           ["MissingHardwareComponent"], answered


def test_a_silenced_alert_is_not_answered_as_one_nothing_is_quietening(rig, tmp_path,
                                                                      monkeypatch):
    """
    Prometheus knows nothing of silences, so an alert a silence is holding down is plain
    firing there. Each service's own words are kept - a firing relabelled active would be
    this daemon claiming Alertmanager's view of it - the two fields only Alertmanager can
    fill are left out rather than answered empty, which would read as an alert nobody has
    quietened, and the sentence beside them says so in words.
    """
    _prometheus_loaded(tmp_path, monkeypatch, [_firing()])
    backend, _ = _alertmanager_rig(tmp_path, monkeypatch)
    _alertmanager_away(monkeypatch)

    answered = _answered(backend)
    alert = (answered.get("alerts") or [{}])[0]

    assert alert.get("state") == "firing", alert
    assert set(alert) & {"silenced_by", "inhibited_by"} == set(), sorted(alert)
    assert "silence" in answered.get("degraded", ""), answered


def test_the_alerts_answer_names_alertmanager_when_alertmanager_answered(rig, tmp_path,
                                                                        monkeypatch):
    """
    The field is there on both paths. A caller that tells the two apart by the absence of a
    key learns that by being wrong once, and the point of the field is that it never is.
    Everything else about the answer is what it was.
    """
    backend, _ = _alertmanager_rig(tmp_path, monkeypatch,
                                   {"/alerts": (200, [_suppressed()])})

    answer = backend.alerts()

    assert answer.get("source") == "alertmanager", answer
    assert answer["count"] == 1, answer
    assert answer["alerts"][0]["state"] == "suppressed", answer["alerts"][0]
    assert answer["alerts"][0]["silenced_by"] == ["4b1c7d5e"], answer["alerts"][0]
    assert "degraded" not in answer, answer


def test_nothing_about_a_silence_falls_back_while_alertmanager_is_away(rig, tmp_path,
                                                                      monkeypatch):
    """
    A silence lives at Alertmanager and nowhere else, so there is nothing to answer one
    from and nothing to write one to. Making one, ending one and listing them all refuse
    while it is away, with Prometheus answering and its plugin loaded beside them.

    Pins what must not change rather than a change: these refuse before this fallback and
    after it, and the fallback reaching any of them is what this fires on.
    """
    from types import SimpleNamespace

    from trixd.common.errors import BackendFailure

    _prometheus_loaded(tmp_path, monkeypatch, [_firing()])
    backend, _ = _alertmanager_rig(tmp_path, monkeypatch)
    _alertmanager_away(monkeypatch)
    harry = SimpleNamespace(name="harry")

    for attempt in (lambda: backend.silences(),
                    lambda: backend.silence({"matchers": [{"label": "hostname",
                                                           "value": "node001"}],
                                             "comment": "Replacing a DIMM"}, caller=harry),
                    lambda: backend.expire({"silence_id": "abc-123"}, caller=harry)):
        with pytest.raises(BackendFailure) as refused:
            attempt()
        assert refused.value.status_code == 502, refused.value
        assert "Alertmanager is not answering" in str(refused.value), str(refused.value)


def test_the_alerts_fall_back_through_the_loaded_prometheus_plugin(rig, tmp_path,
                                                                   monkeypatch):
    """
    Asked for by name, so what answers is the backend that plugin's own routes answer from -
    the address it probed, the configuration it holds - and what a reload of it replaces. A
    second one built here would be a second copy of all of that, going stale at the reload
    with nothing to say so.
    """
    from types import SimpleNamespace

    standing = SimpleNamespace(reported_alerts=lambda: {
        "count": 1, "alerts": [{"name": "AskedTheLoadedOne", "state": "firing"}]})
    _prometheus_loaded(tmp_path, monkeypatch, backend=standing)
    backend, _ = _alertmanager_rig(tmp_path, monkeypatch)
    _alertmanager_away(monkeypatch)

    answered = _answered(backend)

    assert [one.get("name") for one in answered.get("alerts") or []] == \
           ["AskedTheLoadedOne"], answered


def test_the_refusal_stands_where_the_prometheus_plugin_is_not_loaded(rig, tmp_path,
                                                                     monkeypatch):
    """
    An operator who unplugged the plugin that owns this read has unplugged the fallback with
    it, and a controller that never had it never had one. The Alertmanager refusal is then
    the answer, rather than a read going round the control surface.

    Pins the decision rather than a change: this refuses before the fallback as well, and a
    fallback that reaches past an unloaded plugin is what it fires on.
    """
    from trixd.common.errors import BackendFailure

    backend, _ = _alertmanager_rig(tmp_path, monkeypatch)
    _alertmanager_away(monkeypatch)

    with pytest.raises(BackendFailure) as refused:
        backend.alerts()

    assert refused.value.status_code == 502, refused.value
    assert "Alertmanager is not answering" in str(refused.value), str(refused.value)
    assert "Prometheus" not in str(refused.value), str(refused.value)


def test_a_prometheus_that_is_away_as_well_is_one_refusal_naming_both(rig, tmp_path,
                                                                     monkeypatch):
    """
    Falling back onto something that is not there must not answer a question about
    Alertmanager with Prometheus' silence. One refusal, naming both, so whoever reads it
    knows there is nothing further to ask.
    """
    from trixd.common.errors import BackendFailure
    from trixd.plugins.prometheus import backend as prometheus

    _prometheus_loaded(tmp_path, monkeypatch)

    def refusing(url, **kwargs):
        """
        A Prometheus that is not listening either.
        """
        raise prometheus.requests.exceptions.ConnectionError("connection refused")

    monkeypatch.setattr(prometheus.requests, "get", refusing)
    backend, _ = _alertmanager_rig(tmp_path, monkeypatch)
    _alertmanager_away(monkeypatch)

    with pytest.raises(BackendFailure) as refused:
        backend.alerts()

    assert refused.value.status_code == 502, refused.value
    assert "Alertmanager is not answering" in str(refused.value), str(refused.value)
    assert "Prometheus is not answering" in str(refused.value), str(refused.value)


def test_the_read_the_alerts_fall_back_to_keeps_out_whoever_this_route_does(rig):
    """
    The fallback hands a caller admitted here a document the other plugin's own route
    guards, so that route may not be the stricter of the two. Read from both shipped
    manifests rather than asserted of the roles they hold today, so raising either one
    arrives here rather than at a customer.
    """
    import yaml

    from trixd.common.constants import MINIMUMS
    from trixd.core.plugins import manifest as manifests

    here = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    other = manifests.parse(yaml.safe_load(
        open(os.path.join(here, "trixd/plugins/prometheus/manifest.yaml"), encoding="utf-8")))
    ours = [one for one in _alertmanager_manifest().endpoints if one.path == "alerts"]
    theirs = [one for one in other.endpoints if one.path == "reported/alerts"]

    def rung(endpoint) -> int:
        """
        Where a route sits on the ladder, with an undeclared minimum at the bottom of it.

        A route the gate reads no role on declares none at all, and reading that as missing
        would fail this on a lookup rather than on what it is here to say.
        """
        return MINIMUMS.index(endpoint.minimum) if endpoint.minimum in MINIMUMS else 0

    assert ours and theirs, "a route the fallback is between was not found"
    assert rung(theirs[0]) <= rung(ours[0]), \
        f"{theirs[0].minimum} is above {ours[0].minimum}, so this route answers past it"


class _Pair:
    """
    Two controllers' hardware rule files in one process: the prometheus plugin loaded in the
    rig as it is on a controller, and a peer whose own route handlers answer what the rig
    asks it over HTTP. Only the HTTP client is stood in for.
    """

    PEER = "ctrl2"

    def __init__(self, rig, tmp_path, monkeypatch, nodes: dict) -> None:
        """
        Luna answering `nodes` on this controller; nothing held on either side yet.
        """
        import sys

        import jwt
        import time

        from trixd.core.plugins import loader
        from trixd.core.plugins.loader import MODULE_PREFIX
        from trixd.core.plugins.registry import current as registry
        from trixd.core.replication import outbox, peering
        from trixd.plugins.prometheus import backend as prometheus
        from trixd.utils import shell

        # The module, which the package's own `client` name hides behind the client itself.
        luna_client = sys.modules["trixd.plugins.luna.client"]

        self.here_dir, self.there_dir = tmp_path / "here", tmp_path / "there"
        self.here_dir.mkdir()
        self.there_dir.mkdir()
        self.nodes = dict(nodes)
        self.asked_luna, self.calls, self.reloads = [], [], []
        # Per path: what stands in for the answer the peer's handler gave. `down` is the
        # number of the call from which nothing answers at all, 0 for never.
        self.tamper, self.down, self.status = {}, 0, {}
        pair = self

        class Luna:
            """
            Luna on this controller.
            """

            def nodes(self):
                """
                Every node, counted: a pair that agrees must not ask.
                """
                pair.asked_luna.append("nodes")
                if isinstance(pair.nodes, Exception):
                    raise pair.nodes
                return pair.nodes

            def node(self, name):
                """
                One node, or None.
                """
                return pair.nodes.get(name)

        def reload(argv, **kwargs):
            """
            The reload command, counted.
            """
            self.reloads.append(argv)
            return SimpleNamespace(ok=True, out="", err="")

        # Before the plugin loads: its renders run as it does, and they must find this
        # directory and this Luna rather than a controller's own.
        monkeypatch.setattr(luna_client, "current", lambda: Luna())
        monkeypatch.setattr(prometheus, "luna", lambda: SimpleNamespace(node=lambda name: None))
        monkeypatch.setattr(shell, "run", reload)
        prometheus.Backend().config(body={"rules_directory": str(self.here_dir)})
        loader.load(rig, "prometheus")
        self.here = registry().get("prometheus").backend
        loaded = sys.modules[f"{MODULE_PREFIX}prometheus.backend"]
        monkeypatch.setattr(loaded, "luna", lambda: Luna())
        monkeypatch.setattr(loaded, "RELOADS", loaded.SharedReload())
        self.loaded = loaded
        self.there = prometheus.Backend()
        self.there._rules_dir = lambda: str(self.there_dir)
        self.reloads.clear()
        self.asked_luna.clear()

        token = jwt.encode({"exp": time.time() + 3600}, "k" * 32, algorithm="HS256")
        monkeypatch.setattr(peering.requests, "post", lambda url, **kwargs: SimpleNamespace(
            status_code=201, json=lambda: {"token": token}))
        monkeypatch.setattr(peering.requests, "get", self._get)
        # After the load, so the trigger is not started under the test: a pass is run by hand.
        monkeypatch.setattr(outbox, "peers", lambda: [self.PEER])

    def _get(self, url, params=None, headers=None, timeout=None, verify=None, stream=False):
        """
        The peer, answering from its own handlers.
        """
        import json

        import requests

        path = url.split(API_PREFIX, 1)[1].lstrip("/")
        self.calls.append((path, dict(params or {})))
        if self.down and len(self.calls) >= self.down:
            raise requests.ConnectionError(f"{self.PEER} is not answering")
        assert url.startswith(f"https://{self.PEER}{API_PREFIX}/"), url
        assert headers and headers.get("x-access-tokens"), "the peer was asked with no token"
        assert timeout and stream, "an unbounded read of a peer"
        if path == "prometheus/hw-rules-held":
            answer = self.there.held_hw_rules()
        elif path == "prometheus/hw-rules":
            answer = self.there.list_hw_rules(SimpleNamespace(query_params=params or {}))
        else:
            return _PeerAnswer(404, b'{"message": "Not Found"}')
        if path in self.status:
            return _PeerAnswer(self.status[path], b"{}")
        if path in self.tamper:
            answer = self.tamper[path](answer, dict(params or {}))
        body = answer if isinstance(answer, bytes) else json.dumps(answer).encode("utf-8")
        return _PeerAnswer(200, body)

    def compare(self):
        """
        One pass of whatever the daemon runs to compare with its peer, or None where it
        runs nothing of the kind.
        """
        from trixd.core.render import triggers

        trigger = triggers.states() and triggers._triggers.get("prometheus_hw_rules")
        return trigger.once() if trigger else None

    def held(self, where) -> list:
        """
        The rule files in one controller's directory, by name.
        """
        return sorted(name for name in os.listdir(where) if name.startswith("trix.hw."))

    def owed(self) -> int:
        """
        How many rows the outbox holds, in any state.
        """
        from sqlalchemy import func, select

        from trixd.db import engine as database
        from trixd.db import models

        handle = database.session()
        try:
            return handle.scalar(select(func.count()).select_from(models.Outbox))
        finally:
            handle.close()


class _PeerAnswer:
    """
    What the HTTP client hands back: a status and a body read in pieces.
    """

    def __init__(self, status_code: int, body: bytes) -> None:
        """
        One answer.
        """
        self.status_code, self.body, self.read = status_code, body, 0

    def __enter__(self):
        """
        Used as the client's own answer is.
        """
        return self

    def __exit__(self, *_):
        """
        Nothing to close.
        """
        return False

    def iter_content(self, size: int):
        """
        The body in pieces, counting what was actually taken.
        """
        for start in range(0, len(self.body), size):
            self.read += size
            yield self.body[start:start + size]


@pytest.fixture()
def said_by():
    """
    Collect what one of the daemon's loggers says, at every level, until the test ends.
    """
    import logging as logmodule

    from trixd.common import logging as trixlog

    listening = []

    def listen(name: str) -> list:
        """
        Everything that logger says from here on.
        """
        records = []
        handler = logmodule.Handler()
        handler.emit = records.append
        logger = trixlog.get(name)
        listening.append((logger, handler, logger.level))
        logger.setLevel(logmodule.DEBUG)
        logger.addHandler(handler)
        return records

    yield listen
    for logger, handler, level in listening:
        logger.removeHandler(handler)
        logger.setLevel(level)


NODE1 = {"node001": {"hostname": "node001.cluster", "group": "compute"}}


def test_a_rule_file_only_the_peer_holds_arrives_with_nothing_owed(rig, tmp_path, monkeypatch):
    """
    The file a node's own controller wrote and never had cause to send: the node asks
    again at every boot, is answered that nothing changed, and nothing is replicated, so
    no row is ever owed. The other controller takes it from the peer instead, as the peer
    holds it - the same parts, the same switches - under the host and group Luna holds
    here, with one reload and without sending anything back.
    """
    import yaml

    pair = _Pair(rig, tmp_path, monkeypatch, NODE1)
    source = _hw_file(pair.there_dir, "node001.cluster", "old-group", parts=("memory", "disk"))
    theirs = yaml.safe_load(source.read_text(encoding="utf-8"))
    theirs["groups"][0]["rules"][1]["labels"].update({"nhc": False, "disabled": True})
    source.write_text(yaml.safe_dump(theirs), encoding="utf-8")
    assert pair.held(pair.here_dir) == [] and pair.owed() == 0, "not the case being measured"

    pair.compare()

    assert pair.held(pair.here_dir) == ["trix.hw.node001.cluster.rules"], \
        "the peer holds this node's rules, nothing is owed, and they did not arrive"
    ours = yaml.safe_load((pair.here_dir / "trix.hw.node001.cluster.rules").read_text("utf-8"))
    rules = ours["groups"][0]["rules"]
    assert [rule["labels"] for rule in rules] == \
        [rule["labels"] for rule in theirs["groups"][0]["rules"]], \
        "a node's own switches did not survive the copy"
    assert [rule["expr"].replace("compute", "old-group") for rule in rules] == \
        [rule["expr"] for rule in theirs["groups"][0]["rules"]], \
        "the parts are not the ones the peer recorded, relabelled to the group held here"
    assert all('luna_group="compute"' in rule["expr"] for rule in rules)
    assert len(pair.reloads) == 1, f"one reload for the pass, not {len(pair.reloads)}"
    assert pair.owed() == 0, "the copy was sent back to the controller it came from"
    assert yaml.safe_load(source.read_text(encoding="utf-8")) == theirs, "the peer's file moved"
    # What was written is what the reconcile wants, or the next one undoes it.
    again = pair.here._reconcile_hw_rules(pair.nodes)
    assert again == {"repaired": [], "retired": [], "superseded": []}, again

    pair.reloads.clear()
    pair.compare()
    assert pair.reloads == [], "a pair that now agrees reloaded Prometheus again"
    assert [path for path, _ in pair.calls].count("prometheus/hw-rules") == 1, \
        "a file that had arrived was asked for again"


def test_a_node_luna_does_not_hold_here_is_not_given_rules_by_the_peer(rig, tmp_path,
                                                                       monkeypatch):
    """
    What keeps a retired file retired: the node has to be in Luna on this controller. A
    peer that was never told of the delete still holds the file, and it is left there -
    deleted before the pass, or by the hook between two passes.
    """
    pair = _Pair(rig, tmp_path, monkeypatch, {
        **NODE1, "node002": {"hostname": "node002.cluster", "group": "compute"}})
    for host in ("node001.cluster", "node002.cluster", "node003.cluster"):
        _hw_file(pair.there_dir, host, "compute")

    counts = pair.compare()
    assert pair.held(pair.here_dir) == ["trix.hw.node001.cluster.rules",
                                        "trix.hw.node002.cluster.rules"], \
        "the nodes Luna holds here did not get their rules, so nothing was told apart"
    assert counts["lacking"] == 1, counts

    # The node is deleted at Luna, the hook retires its file here, and the peer keeps its own.
    del pair.nodes["node002"]
    assert "node002" in pair.here.node_deleted("node002")
    assert pair.held(pair.here_dir) == ["trix.hw.node001.cluster.rules"]
    for _ in range(2):
        counts = pair.compare()
    assert pair.held(pair.here_dir) == ["trix.hw.node001.cluster.rules"], \
        "a deleted node's rules came back from a peer that still holds them"
    assert counts["lacking"] == 2, counts


def test_a_name_two_nodes_answer_to_takes_nothing_from_the_peer(rig, tmp_path, monkeypatch):
    """
    Two nodes Luna gives one hostname cannot say whose file the peer's is, and a file
    under a name that is not the node's hostname here is the peer's own to repair first.
    """
    pair = _Pair(rig, tmp_path, monkeypatch, {
        **NODE1,
        "sled1": {"hostname": "twin.cluster", "group": "compute"},
        "sled2": {"hostname": "twin.cluster", "group": "gpu"},
        "node005": {"hostname": "node005.cluster", "group": "compute"}})
    for host in ("node001.cluster", "twin.cluster", "node005"):
        _hw_file(pair.there_dir, host, "compute")

    pair.compare()

    assert "trix.hw.node001.cluster.rules" in pair.held(pair.here_dir), \
        "nothing arrived at all, so the names below were not what kept theirs away"
    assert pair.held(pair.here_dir) == ["trix.hw.node001.cluster.rules"], \
        "a file was taken for a name that does not say which node it is"
    assert {params.get("nodes") for path, params in pair.calls
            if path == "prometheus/hw-rules"} == {"node001.cluster"}


def test_a_rule_file_held_on_both_controllers_is_counted_and_never_changed(
        rig, tmp_path, monkeypatch, client):
    """
    Each controller generates from its own Prometheus, so two files for one node differing
    is ordinary: counted where a monitor reads it, with health still ok, and neither file
    touched or fetched.
    """
    pair = _Pair(rig, tmp_path, monkeypatch, {
        **NODE1, "node002": {"hostname": "node002.cluster", "group": "compute"}})
    _hw_file(pair.there_dir, "node001.cluster", "compute", parts=("memory", "disk"))
    _hw_file(pair.there_dir, "node002.cluster", "compute")
    mine = _hw_file(pair.here_dir, "node001.cluster", "compute", parts=("memory",))
    same = _hw_file(pair.here_dir, "node002.cluster", "compute")
    before = (mine.read_bytes(), os.stat(mine).st_mtime_ns, os.stat(same).st_mtime_ns)

    pair.compare()

    health = client.get(f"{API_PREFIX}/system/health").json()
    said = health["triggers"].get("prometheus_hw_rules", {})
    assert said.get("differing") == 1 and said.get("lacking") == 0, \
        f"one file differs and health says {said}"
    assert health["status"] == "ok" and said["answering"] is True, health
    assert all(isinstance(value, (int, float)) for value in said.values()), said
    assert (mine.read_bytes(), os.stat(mine).st_mtime_ns, os.stat(same).st_mtime_ns) == before, \
        "a file both controllers hold was rewritten"
    assert [path for path, _ in pair.calls] == ["prometheus/hw-rules-held"], pair.calls
    assert pair.reloads == [] and pair.asked_luna == [], \
        "a pair holding the same names asked Luna or reloaded Prometheus"


def _bad_documents() -> dict:
    """
    What a peer must not be able to have written here, each one rule away from sound.
    """
    sound = 'absent(lshw_device{hostname="node002.cluster",luna_group="compute",class="disk"})'

    def document(**rule):
        """
        A one-rule document, sound but for what is given.
        """
        return {"groups": [{"name": "trinityx_hw", "rules": [
            {"alert": "MissingHardwareComponent", "expr": sound,
             "labels": {"nhc": True, "disabled": False}, **rule}]}]}

    return {
        "another expression": document(expr="vector(1)"),
        "more than the one selector": document(expr=sound + " or vector(1)"),
        "another metric": document(expr=sound.replace("lshw_device", "up")),
        "no host selected by name": document(expr='absent(lshw_device{class="disk"})'),
        "a host selected by pattern": document(
            expr='absent(lshw_device{hostname=~".*",class="disk"})'),
        "a value closing its quote early": document(
            expr='absent(lshw_device{hostname="node002.cluster",product="3.5" disk"})'),
        "another alert": document(alert="Anything"),
        "an expression that is no text": document(expr={"a": 1}),
        "labels that are no mapping": document(labels=["nhc"]),
        "labels that are empty and no mapping": document(labels=[]),
        "a label holding a mapping": document(labels={"nhc": {"a": 1}}),
        "a field Prometheus has no rule for": document(record="up"),
        "a wait that is no duration": document(**{"for": {"a": 1}}),
        "annotations that are a list": document(annotations=["x"]),
        "a group carrying more than its rules": {"groups": [
            {**document()["groups"][0], "limit": {"a": 1}}]},
        "a rule that is no mapping": {"groups": [{"name": "trinityx_hw", "rules": ["x"]}]},
        "no rules": {"groups": [{"name": "trinityx_hw", "rules": []}]},
        "no groups": {"groups": []},
        "a key beside the groups": {**document(), "global": {"evaluation_interval": "1s"}},
        "groups that are no list": {"groups": {"rules": []}},
        "no document": None,
        "a list": [1, 2],
    }


@pytest.mark.parametrize("what", sorted(_bad_documents()))
def test_what_a_peer_answers_is_checked_before_it_is_written(rig, tmp_path, monkeypatch,
                                                             said_by, what):
    """
    A peer's answer is loaded by Prometheus as written, so only a hardware rule document
    is: this alert, this metric, a host selected by name. One that is not costs that file
    and not the one beside it.
    """
    pair = _Pair(rig, tmp_path, monkeypatch, {
        **NODE1, "node002": {"hostname": "node002.cluster", "group": "compute"}})
    _hw_file(pair.there_dir, "node001.cluster", "compute")
    _hw_file(pair.there_dir, "node002.cluster", "compute")
    bad = _bad_documents()[what]

    def answer(real, params):
        """
        node002's document replaced; node001's as the peer's handler gave it.
        """
        if params.get("nodes") == "node002.cluster":
            real["nodes"][0]["document"] = bad
        return real

    pair.tamper["prometheus/hw-rules"] = answer
    said = said_by("prometheus")
    counts = pair.compare()

    assert pair.held(pair.here_dir) == ["trix.hw.node001.cluster.rules"], \
        f"{what}: the sound file beside it has to arrive, and this one must not"
    assert counts["lacking"] == 1, counts
    assert len(pair.reloads) == 1
    summary = [record for record in said if "hardware rules from" in record.getMessage()]
    assert len(summary) == 1 and summary[0].levelname == "WARNING", \
        [record.getMessage() for record in said]
    assert "1 copied, 1 not taken" in summary[0].getMessage(), summary[0].getMessage()
    assert [name for name in os.listdir(pair.here_dir) if name.endswith(".tmp")] == []


def test_a_peers_answer_is_bounded_per_file_and_per_list(rig, tmp_path, monkeypatch):
    """
    Nothing a peer answers is read without limit: a rule file past its bound costs that
    file, a list past its bound costs the pass, and neither is read to its end.
    """
    pair = _Pair(rig, tmp_path, monkeypatch, {
        **NODE1, "node002": {"hostname": "node002.cluster", "group": "compute"}})
    _hw_file(pair.there_dir, "node001.cluster", "compute")
    _hw_file(pair.there_dir, "node002.cluster", "compute",
             parts=tuple(f"part{index}" for index in range(400)))
    monkeypatch.setattr(pair.loaded, "PEER_FILE_LIMIT", 8192, raising=False)

    counts = pair.compare()
    assert pair.held(pair.here_dir) == ["trix.hw.node001.cluster.rules"], \
        "a rule file past the bound was written, or took the one beside it with it"
    assert counts == {"lacking": 1, "differing": 0}, counts

    answers = []
    monkeypatch.setattr(pair.loaded, "PEER_LIST_LIMIT", 100, raising=False)
    pair.tamper["prometheus/hw-rules-held"] = lambda real, params: answers.append(
        _PeerAnswer(200, b"[" + b"1," * 500000 + b"1]")) or answers[-1].body
    get = pair._get
    monkeypatch.setattr(peering_module().requests, "get",
                        lambda url, **kwargs: answers.append(get(url, **kwargs)) or answers[-1])
    pair.calls.clear()
    pair.compare()
    assert [path for path, _ in pair.calls] == ["prometheus/hw-rules-held"], \
        "a list past its bound was acted on"
    assert answers[-1].read <= 2 * 65536, f"{answers[-1].read} bytes of a list bounded at 100"
    health = triggers_module().states()["prometheus_hw_rules"]
    assert health["answering"] is False, "a pass that could not read the peer reads as one that did"


def peering_module():
    """
    The peer client, whose HTTP calls the pair stands in for.
    """
    from trixd.core.replication import peering

    return peering


def triggers_module():
    """
    The register of background triggers.
    """
    from trixd.core.render import triggers

    return triggers


def test_a_name_the_peer_lists_never_becomes_a_path(rig, tmp_path, monkeypatch):
    """
    The file written is named from Luna's record here, and a name on the peer's list that
    is no host name is not looked at - not even where Luna were to hold a node by it.
    """
    pair = _Pair(rig, tmp_path, monkeypatch, {
        **NODE1, "evil": {"hostname": "../../escaped", "group": "compute"}})
    _hw_file(pair.there_dir, "node001.cluster", "compute")
    pair.tamper["prometheus/hw-rules-held"] = lambda real, params: {"nodes": real["nodes"] + [
        {"node": "../../escaped", "digest": "0" * 16},
        {"node": "node001.cluster/../../escaped", "digest": "0" * 16},
        {"node": {"a": 1}}, "text", None]}

    pair.compare()

    assert pair.held(pair.here_dir) == ["trix.hw.node001.cluster.rules"], \
        "the sound entry on the same list did not arrive"
    written = sorted(os.path.relpath(os.path.join(root, name), tmp_path)
                     for root, _, names in os.walk(tmp_path) for name in names
                     if "escaped" in name)
    assert written == [], f"a name off the peer's list reached the disk: {written}"
    assert {params.get("nodes") for path, params in pair.calls
            if path == "prometheus/hw-rules"} == {"node001.cluster"}


def test_a_peer_on_an_older_build_is_skipped_quietly_and_said_once(rig, tmp_path, monkeypatch,
                                                                   said_by):
    """
    A controller not yet upgraded serves no list of its rule files. That is no error, on
    no pass, and it is said once rather than every five minutes.
    """
    pair = _Pair(rig, tmp_path, monkeypatch, NODE1)
    _hw_file(pair.there_dir, "node001.cluster", "compute")
    pair.status["prometheus/hw-rules-held"] = 404
    said = said_by("prometheus.peer")

    for _ in range(3):
        pair.compare()

    lines = [record for record in said if PAIR_PEER in record.getMessage()]
    assert len(lines) == 1, f"said {len(lines)} times in three passes"
    assert lines[0].levelname == "INFO" and "older" in lines[0].getMessage(), lines[0].getMessage()
    assert [path for path, _ in pair.calls] == ["prometheus/hw-rules-held"] * 3, pair.calls
    assert pair.held(pair.here_dir) == [] and pair.reloads == []
    assert triggers_module().states()["prometheus_hw_rules"]["answering"] is True

    # Upgraded: the next pass takes what it holds.
    del pair.status["prometheus/hw-rules-held"]
    pair.compare()
    assert pair.held(pair.here_dir) == ["trix.hw.node001.cluster.rules"]


PAIR_PEER = _Pair.PEER


def test_a_dark_peer_costs_one_call_a_pass_and_is_said_once(rig, tmp_path, monkeypatch,
                                                            said_by):
    """
    A peer that is away is asked once per pass and no more, said once, and taken from
    again when it is back - also when it goes away part way through a pass.
    """
    nodes = {f"node00{index}": {"hostname": f"node00{index}.cluster", "group": "compute"}
             for index in range(1, 5)}
    pair = _Pair(rig, tmp_path, monkeypatch, nodes)
    for index in range(1, 5):
        _hw_file(pair.there_dir, f"node00{index}.cluster", "compute")
    said = said_by("prometheus.peer")

    pair.down = 1
    for _ in range(3):
        pair.compare()
    assert len(pair.calls) == 3, f"{len(pair.calls)} calls to a dark peer in three passes"
    warned = [record for record in said if record.levelname == "WARNING"]
    assert len(warned) == 1, [record.getMessage() for record in said]
    assert triggers_module().states()["prometheus_hw_rules"]["answering"] is False
    assert pair.held(pair.here_dir) == []

    # Back, then gone again after the list and one file: the rest is not asked for.
    pair.calls.clear()
    pair.down = 3
    pair.compare()
    assert len(pair.calls) == 3, f"asked {len(pair.calls)} times of a peer that went away"
    assert pair.held(pair.here_dir) == ["trix.hw.node001.cluster.rules"]
    assert len(pair.reloads) == 1, "what did arrive was not reloaded for"

    pair.down = 0
    pair.compare()
    assert len(pair.held(pair.here_dir)) == 4
    assert triggers_module().states()["prometheus_hw_rules"]["answering"] is True


def test_a_pass_takes_a_bounded_number_of_files_and_the_next_carries_on(rig, tmp_path,
                                                                        monkeypatch):
    """
    An estate found missing as a whole arrives over several passes, one reload each, and
    files that cannot be taken do not hold the head of the queue against the rest.
    """
    nodes = {f"node00{index}": {"hostname": f"node00{index}.cluster", "group": "compute"}
             for index in range(1, 8)}
    pair = _Pair(rig, tmp_path, monkeypatch, nodes)
    for index in range(1, 8):
        _hw_file(pair.there_dir, f"node00{index}.cluster", "compute")
    monkeypatch.setattr(pair.loaded, "PEER_FILES_PER_PASS", 2, raising=False)

    def answer(real, params):
        """
        The first two in order are never deliverable.
        """
        if params.get("nodes") in ("node001.cluster", "node002.cluster"):
            real["nodes"][0]["document"] = {"groups": []}
        return real

    pair.tamper["prometheus/hw-rules"] = answer

    arrived = []
    for _ in range(4):
        pair.reloads.clear()
        pair.calls.clear()
        pair.compare()
        asked = [params["nodes"] for path, params in pair.calls if path == "prometheus/hw-rules"]
        assert len(asked) <= 2, f"{len(asked)} files asked for in a pass bounded at two"
        assert len(pair.reloads) <= 1, f"{len(pair.reloads)} reloads in one pass"
        arrived.append(len(pair.held(pair.here_dir)))
    assert arrived == [0, 2, 4, 5], \
        f"the files that can be taken did not all arrive behind two that cannot: {arrived}"


def test_a_file_the_node_asked_for_meanwhile_is_not_overwritten(rig, tmp_path, monkeypatch,
                                                                said_by):
    """
    A node may ask for its own rules while the peer's copy of them is on its way. The
    file that appeared stands, whole, and is not counted as a failure.
    """
    pair = _Pair(rig, tmp_path, monkeypatch, {
        **NODE1, "node002": {"hostname": "node002.cluster", "group": "compute"}})
    _hw_file(pair.there_dir, "node001.cluster", "compute", parts=("memory", "disk"))
    _hw_file(pair.there_dir, "node002.cluster", "compute")
    appeared = {}

    def answer(real, params):
        """
        node001's own file lands while the peer's is in flight.
        """
        if params.get("nodes") == "node001.cluster":
            appeared["bytes"] = _hw_file(pair.here_dir, "node001.cluster", "compute",
                                         parts=("memory",)).read_bytes()
        return real

    pair.tamper["prometheus/hw-rules"] = answer
    said = said_by("prometheus")
    pair.compare()

    assert pair.held(pair.here_dir) == ["trix.hw.node001.cluster.rules",
                                        "trix.hw.node002.cluster.rules"], \
        "the file beside it did not arrive, so the pass did not get as far as the race"
    assert appeared, "nothing appeared meanwhile, so no race was run"
    assert (pair.here_dir / "trix.hw.node001.cluster.rules").read_bytes() == appeared["bytes"], \
        "the node's own file was replaced by the peer's"
    assert [name for name in os.listdir(pair.here_dir) if name.endswith(".tmp")] == []
    summary = [record for record in said if "hardware rules from" in record.getMessage()]
    assert [record.levelname for record in summary] == ["INFO"], \
        [record.getMessage() for record in said]
    assert "1 copied, 0 not taken" in summary[0].getMessage(), summary[0].getMessage()


def test_nothing_is_asked_of_a_peer_where_replication_is_off(rig, tmp_path, monkeypatch):
    """
    No peer, or the switch off, is nothing compared: no call, no thread, no file.
    """
    from trixd.common import settings as configuration
    from trixd.core.replication import outbox

    pair = _Pair(rig, tmp_path, monkeypatch, NODE1)
    _hw_file(pair.there_dir, "node001.cluster", "compute")
    assert pair.compare() is not None and pair.held(pair.here_dir), \
        "nothing arrives with replication on either, so off proves nothing"
    os.remove(pair.here_dir / "trix.hw.node001.cluster.rules")
    pair.calls.clear()

    monkeypatch.undo()
    trigger = triggers_module()._triggers["prometheus_hw_rules"]
    monkeypatch.setattr(peering_module().requests, "get", pair._get)
    monkeypatch.setattr(type(trigger), "_loop", lambda self: None)
    for peers, enabled in (([], True), (["ctrl2:7070"], False)):
        config = configuration.current()
        monkeypatch.setattr(config, "replication",
                            configuration.ReplicationSettings(peers=peers, enabled=enabled))
        assert outbox.peers() == []
        assert trigger.start() is False, f"a comparison started with {peers}, enabled {enabled}"
        trigger.once()
        assert pair.calls == [] and pair.held(pair.here_dir) == [], (peers, enabled, pair.calls)


def test_the_list_of_rule_files_is_served_without_reading_one_as_a_document(
        rig, tmp_path, monkeypatch, client, headers):
    """
    What a peer asks every pass has to stay cheap at any size of estate: names and a digest
    of the bytes, and no file parsed to answer it.
    """
    import hashlib

    pair = _Pair(rig, tmp_path, monkeypatch, NODE1)
    one = _hw_file(pair.here_dir, "node001.cluster", "compute")
    (pair.here_dir / "trix.hw.node002.cluster.rules").write_text("{ not: yaml: [", "utf-8")
    (pair.here_dir / "trix.generic.rules").write_text("groups: []\n", "utf-8")
    monkeypatch.setattr(pair.loaded, "_read_yaml",
                        lambda path: pytest.fail(f"{path} was parsed to list the names"))

    answer = client.get(f"{API_PREFIX}/prometheus/hw-rules-held", headers=headers)

    assert answer.status_code == 200, answer.text
    assert [entry["node"] for entry in answer.json()["nodes"]] == \
        ["node001.cluster", "node002.cluster"], answer.json()
    assert answer.json()["nodes"][0]["digest"] == \
        hashlib.sha256(one.read_bytes()).hexdigest()[:16]
    assert client.get(f"{API_PREFIX}/prometheus/hw-rules-held").status_code == 401


def test_an_unreadable_or_empty_node_list_takes_nothing(rig, tmp_path, monkeypatch):
    """
    Luna saying nothing is not Luna holding no nodes, and neither is a reason to write.
    """
    from trixd.common.errors import ServiceUnavailable

    pair = _Pair(rig, tmp_path, monkeypatch, NODE1)
    _hw_file(pair.there_dir, "node001.cluster", "compute")
    held = pair.nodes
    for nodes in ({}, ServiceUnavailable("Luna is not answering")):
        pair.nodes = nodes
        pair.compare()
        assert pair.held(pair.here_dir) == [] and pair.reloads == [], nodes
    pair.nodes = held
    pair.compare()
    assert pair.held(pair.here_dir) == ["trix.hw.node001.cluster.rules"], \
        "nothing arrives with Luna answering either, so the two above prove nothing"


def test_a_pass_over_four_thousand_files_at_rest_reads_names_and_nothing_else(
        rig, tmp_path, monkeypatch):
    """
    The pass that finds nothing to do is the one that runs every five minutes for ever, on
    both controllers: one call to the peer, no call to Luna, no file parsed or written.
    """
    import shutil
    import time

    pair = _Pair(rig, tmp_path, monkeypatch, NODE1)
    first = _hw_file(pair.there_dir, "node0000.cluster", "compute",
                     parts=tuple(f"part{index}" for index in range(20)))
    for index in range(1, 4000):
        shutil.copyfile(first, pair.there_dir / f"trix.hw.node{index:04d}.cluster.rules")
    for name in os.listdir(pair.there_dir):
        shutil.copyfile(pair.there_dir / name, pair.here_dir / name)
    monkeypatch.setattr(pair.loaded, "_read_yaml",
                        lambda path: pytest.fail(f"{path} was parsed by a pass at rest"))

    started = time.perf_counter()
    counts = pair.compare()
    took = time.perf_counter() - started
    assert counts == {"lacking": 0, "differing": 0}, counts

    started = time.perf_counter()
    listed = pair.there.held_hw_rules()
    serving = time.perf_counter() - started
    assert len(listed["nodes"]) == 4000
    assert [path for path, _ in pair.calls] == ["prometheus/hw-rules-held"], pair.calls[:5]
    assert pair.asked_luna == [] and pair.reloads == []
    print(f"\n4000 files at rest: the peer lists them in {serving * 1000:.0f} ms, "
          f"the whole pass takes {took * 1000:.0f} ms")
    assert took < 10, f"a pass at rest over 4000 files took {took:.1f} s"


def _held_mid_pass(pair, hosts):
    """
    A peer holding `hosts`, whose answer for the first file asked for waits until released:
    a pass caught in flight, as one is for as long as a peer is slow to answer.
    """
    for host in hosts:
        _hw_file(pair.there_dir, host, "compute")
    entered, release, asking = threading.Event(), threading.Event(), []

    def answer(real, params):
        """
        The first file waits; every one notes which thread asked for it.
        """
        asking.append(threading.current_thread())
        if len(asking) == 1:
            entered.set()
            assert release.wait(30), "the pass was never released"
        return real

    pair.tamper["prometheus/hw-rules"] = answer
    return entered, release, asking


def _wait_until(condition, what: str, seconds: float = 20.0) -> None:
    """
    Wait for something another thread does, and say what never happened.
    """
    import time

    deadline = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < deadline, what
        time.sleep(0.01)


THREE_NODES = {f"node00{index}": {"hostname": f"node00{index}.cluster", "group": "compute"}
               for index in (1, 2, 3)}
THREE_HOSTS = [record["hostname"] for record in THREE_NODES.values()]


def test_a_comparison_stopped_mid_pass_and_started_again_goes_on_comparing(
        rig, tmp_path, monkeypatch):
    """
    Stopped and started again while a pass is in flight, the comparison has to be running
    afterwards: the thread that was asked to stop ends between two files, the one that
    replaces it waits for that pass instead of running beside it, and it is the new one
    that brings the rest.
    """
    pair = _Pair(rig, tmp_path, monkeypatch, THREE_NODES)
    entered, release, asking = _held_mid_pass(pair, THREE_HOSTS)
    trigger = triggers_module()._triggers["prometheus_hw_rules"]
    inside, most = [], []
    real = pair.here.hw_rules_from

    def counted(*args, **kwargs):
        """
        How many threads are in a pass over the peer at once.
        """
        inside.append(1)
        most.append(len(inside))
        try:
            return real(*args, **kwargs)
        finally:
            inside.pop()

    pair.here.hw_rules_from = counted
    try:
        assert trigger.start() is True, "the comparison did not start, so nothing is in flight"
        first = trigger.thread
        assert entered.wait(20), "no pass got as far as asking for a file"

        trigger.shutdown()
        again = trigger.start()
        release.set()
        first.join(20)
        assert not first.is_alive(), "the thread asked to stop went on"
        assert again is True and trigger.thread.is_alive() and not trigger.stop.is_set(), \
            "stopped and started again mid-pass, nothing is comparing until the daemon restarts"
        _wait_until(lambda: len(pair.held(pair.here_dir)) == 3, "the rest of the files never arrived")
        assert [thread is first for thread in asking] == [True, False, False], \
            "the thread asked to stop went on to the end of its pass before it ended"
        assert max(most) == 1, f"{max(most)} passes over the peer at once"
        assert trigger.start() is False, "a second thread was started beside a running one"
    finally:
        release.set()
        trigger.shutdown()
        trigger.thread.join(20)


def test_a_plugin_unplugged_mid_pass_and_plugged_again_goes_on_comparing(
        rig, tmp_path, monkeypatch):
    """
    The same through the loader. A reload leaves the comparison running as it is, because
    the trigger is offered again as the same object; an unplug stops it and the plug that
    follows starts it, also while the pass the unplug interrupted is still in flight.
    """
    from trixd.core.plugins import loader

    pair = _Pair(rig, tmp_path, monkeypatch, THREE_NODES)
    entered, release, _ = _held_mid_pass(pair, THREE_HOSTS)
    trigger = triggers_module()._triggers["prometheus_hw_rules"]
    try:
        assert trigger.start() is True, "the comparison did not start, so nothing is in flight"
        first = trigger.thread
        assert entered.wait(20), "no pass got as far as asking for a file"

        loader.load(rig, "prometheus")
        assert trigger.thread is first and first.is_alive() and not trigger.stop.is_set(), \
            "a reload stopped or replaced a comparison that was running"

        loader.unload(rig, "prometheus")
        assert trigger.stop.is_set() and "prometheus_hw_rules" not in triggers_module().states()
        loader.load(rig, "prometheus")
        release.set()
        first.join(20)
        assert not first.is_alive(), "the thread the unplug stopped went on"
        assert triggers_module()._triggers.get("prometheus_hw_rules") is trigger
        assert trigger.thread.is_alive() and not trigger.stop.is_set(), \
            "unplugged and plugged again mid-pass, nothing is comparing until the daemon restarts"
        _wait_until(lambda: len(pair.held(pair.here_dir)) == 3, "the rest of the files never arrived")
    finally:
        release.set()
        trigger.shutdown()
        trigger.thread.join(20)


def test_a_plugin_plugged_into_a_running_daemon_compares_within_seconds(
        rig, tmp_path, monkeypatch):
    """
    A plugin plugged into a running daemon is offered its trigger before the loader holds
    its backend, so the first pass has nothing to compare with. Health must not publish
    that pass as a comparison, and the first comparison follows in seconds rather than an
    interval later.
    """
    from trixd.core.plugins import loader
    from trixd.core.plugins.registry import current as registry
    from trixd.plugins.prometheus import peer

    pair = _Pair(rig, tmp_path, monkeypatch, NODE1)
    trigger = triggers_module()._triggers["prometheus_hw_rules"]
    loader.unload(rig, "prometheus")
    before = trigger.state()["last_pass"]
    # Tolerant, so a build without the shorter wait still reaches the assertions.
    monkeypatch.setattr(peer, "RETRY", 0.05, raising=False)
    early, passed = [], threading.Event()
    real_pass, real_register = trigger._pass, loader._register_renders

    def passing(halted):
        """
        One pass, and what health says and the peer was asked after one the loader held no
        backend for: read here, because the pass after it compares.
        """
        unheld = getattr(registry().get("prometheus"), "backend", None) is None
        try:
            return real_pass(halted)
        finally:
            if unheld:
                early.append((trigger.state(), list(pair.calls)))
            passed.set()

    def registering(*args, **kwargs):
        """
        The loader, kept from holding the backend until the trigger's first pass has run.
        """
        assert passed.wait(20), "the trigger was not started by the plug, so nothing is proven"
        return real_register(*args, **kwargs)

    monkeypatch.setattr(trigger, "_pass", passing)
    monkeypatch.setattr(loader, "_register_renders", registering)
    try:
        loader.load(rig, "prometheus")
        assert early, "no pass ran before the loader held the backend, so nothing is proven"
        said, asked = early[0]
        assert asked == [] and said["last_pass"] == before, \
            f"health says a comparison ran before the peer was asked anything: {said}, {asked}"
        _wait_until(lambda: pair.calls, "plugged in, and the peer was not asked within seconds",
                    seconds=10)
        assert pair.calls[0][0] == "prometheus/hw-rules-held", pair.calls
        assert trigger.state()["last_pass"] > before, "the comparison ran and health does not say so"
    finally:
        trigger.shutdown()
        trigger.thread.join(20)


def _bad_for(pair, host: str):
    """
    Make what the peer answers for one host no hardware rule document.
    """
    def answer(real, params):
        """
        That host's document replaced.
        """
        if params.get("nodes") == host:
            real["nodes"][0]["document"] = {"groups": []}
        return real

    pair.tamper["prometheus/hw-rules"] = answer


def test_a_file_that_cannot_be_copied_is_said_once_and_not_asked_for_again(
        rig, tmp_path, monkeypatch, said_by):
    """
    A file refused for what it says is the same file at the next pass: said once, counted
    as lacking throughout, and not fetched again until the peer lists another digest for
    it. Changed, it is looked at and said again; taken, it is forgotten, so a file that
    comes back refused later is news.
    """
    pair = _Pair(rig, tmp_path, monkeypatch, {
        **NODE1, "node002": {"hostname": "node002.cluster", "group": "compute"}})
    _hw_file(pair.there_dir, "node001.cluster", "compute")
    bad = _hw_file(pair.there_dir, "node002.cluster", "compute")
    _bad_for(pair, "node002.cluster")
    said = said_by("prometheus")

    def lines():
        """
        The summary lines so far, as (level, text).
        """
        return [(record.levelname, record.getMessage()) for record in said
                if "hardware rules from" in record.getMessage()]

    def fetched():
        """
        How often the refused file has been asked for.
        """
        return [params.get("nodes") for path, params in pair.calls
                if path == "prometheus/hw-rules"].count("node002.cluster")

    counts = [pair.compare() for _ in range(4)]
    assert pair.held(pair.here_dir) == ["trix.hw.node001.cluster.rules"], \
        "the file beside it did not arrive, so nothing here was a refusal among copies"
    assert [one["lacking"] for one in counts] == [1, 1, 1, 1], counts
    assert [level for level, _ in lines()] == ["WARNING"], \
        f"one file refused over four passes was said {len(lines())} times: {lines()}"
    assert "1 copied, 1 not taken" in lines()[0][1], lines()
    assert fetched() == 1, f"an unchanged file already refused was asked for {fetched()} times"

    # The peer's file changes and is still no good: looked at again, said again.
    _hw_file(pair.there_dir, "node002.cluster", "compute", parts=("memory",))
    for _ in range(2):
        pair.compare()
    assert fetched() == 2 and len(lines()) == 2, (fetched(), lines())

    # Sound now, under another digest again: taken, with its own summary line.
    del pair.tamper["prometheus/hw-rules"]
    bad.write_bytes(bad.read_bytes() + b"\n")
    pair.compare()
    assert len(pair.held(pair.here_dir)) == 2, "a file that became sound was not taken"
    assert lines()[-1][0] == "INFO" and "1 copied, 0 not taken" in lines()[-1][1], lines()
    assert getattr(pair.here, "peer_refused", {}).get(pair.PEER) == {}, \
        "what is no longer lacking is still remembered"

    # Gone here and refused again, under the digest it was taken with: news.
    os.remove(pair.here_dir / "trix.hw.node002.cluster.rules")
    _bad_for(pair, "node002.cluster")
    for _ in range(2):
        pair.compare()
    assert [level for level, _ in lines()] == ["WARNING", "WARNING", "INFO", "WARNING"], lines()


def test_a_file_the_peer_could_not_hand_over_is_asked_for_again_and_said_once(
        rig, tmp_path, monkeypatch, said_by):
    """
    A failure that is not the file's own doing - the peer erring, the disk refusing the
    write - may be gone at the next pass, so the file is asked for every time; what is said
    once is that it failed, not each time it does.
    """
    pair = _Pair(rig, tmp_path, monkeypatch, NODE1)
    _hw_file(pair.there_dir, "node001.cluster", "compute")
    said = said_by("prometheus")
    pair.status["prometheus/hw-rules"] = 500

    counts = [pair.compare() for _ in range(3)]
    fetched = [path for path, _ in pair.calls].count("prometheus/hw-rules")
    assert fetched == 3, f"a file the peer erred on was asked for {fetched} times in three passes"
    assert [one["lacking"] for one in counts] == [1, 1, 1], counts
    warned = [record.getMessage() for record in said
              if "hardware rules from" in record.getMessage()]
    assert len(warned) == 1, f"said {len(warned)} times in three passes: {warned}"

    del pair.status["prometheus/hw-rules"]
    pair.compare()
    assert pair.held(pair.here_dir) == ["trix.hw.node001.cluster.rules"], \
        "a file the peer can hand over now was not taken"


def _answers_that_are_not_the_file() -> dict:
    """
    What a peer may answer for a file it listed that says nothing about the file itself.
    """
    other = {"groups": [{"name": "trinityx_hw", "rules": [{
        "alert": "MissingHardwareComponent",
        "expr": 'absent(lshw_device{hostname="node003.cluster",luna_group="gpu",class="gpu"})',
        "labels": {"nhc": True, "disabled": False}}]}]}
    return {
        "not JSON": lambda real: b"<html>502 Bad Gateway</html>",
        "cut short": lambda real: b'{"nodes": [{"node": "node001.cluster", "exists": true, "docu',
        "no entry": lambda real: {"nodes": []},
        "two entries": lambda real: {"nodes": real["nodes"] * 2},
        "no longer held": lambda real: {"nodes": [{"node": "node001.cluster", "exists": False}]},
        "no document": lambda real: {"nodes": [{"node": "node001.cluster", "exists": True,
                                                "rules": 2}]},
        "another host's entry": lambda real: {"nodes": [{"node": "node003.cluster",
                                                         "exists": True, "document": other}]},
        "no host named": lambda real: {"nodes": [{"exists": True, "document": other}]},
        "another shape": lambda real: ["nodes"],
        "too long": None,
    }


@pytest.mark.parametrize("what", sorted(_answers_that_are_not_the_file()))
def test_an_answer_that_is_not_the_file_does_not_keep_the_file_away(rig, tmp_path, monkeypatch,
                                                                    said_by, what):
    """
    Only a document that arrived whole and fails the check is the file's own doing. A
    garbled answer, one with no document because the peer let go of the file in between,
    or one for another host says nothing about the file: nothing is written from it, it is
    asked for again at every pass, said once, and taken as soon as the peer hands it over -
    under the digest it had all along.
    """
    pair = _Pair(rig, tmp_path, monkeypatch, NODE1)
    source = _hw_file(pair.there_dir, "node001.cluster", "compute")
    listed = pair.there.held_hw_rules() if hasattr(pair.there, "held_hw_rules") else None
    said = said_by("prometheus")
    answer = _answers_that_are_not_the_file()[what]
    if answer is None:
        monkeypatch.setattr(pair.loaded, "PEER_FILE_LIMIT", 64, raising=False)
    else:
        pair.tamper["prometheus/hw-rules"] = lambda real, params: answer(real)

    for _ in range(3):
        pair.compare()
    assert pair.held(pair.here_dir) == [], f"{what}: something was written from it"
    fetched = [path for path, _ in pair.calls].count("prometheus/hw-rules")
    warned = [record.getMessage() for record in said
              if "hardware rules from" in record.getMessage()]
    assert len(warned) == 1, f"{what}: said {len(warned)} times in three passes: {warned}"

    pair.tamper.pop("prometheus/hw-rules", None)
    monkeypatch.setattr(pair.loaded, "PEER_FILE_LIMIT", 1 << 20, raising=False)
    pair.compare()
    assert pair.there.held_hw_rules() == listed, "the peer's file moved, so this proves nothing"
    assert pair.held(pair.here_dir) == ["trix.hw.node001.cluster.rules"], \
        f"{what}: the peer hands the same file over now, and it is still kept away"
    assert fetched == 3, f"{what}: asked for {fetched} times in three passes"
    assert source.is_file()


def test_a_refusal_is_not_held_against_a_file_listed_without_a_digest(rig, tmp_path,
                                                                      monkeypatch):
    """
    A refusal stands while the digest stands, so a list that carries none for a file has
    nothing for it to stand on: that file is looked at every pass.
    """
    pair = _Pair(rig, tmp_path, monkeypatch, NODE1)
    _hw_file(pair.there_dir, "node001.cluster", "compute")
    _bad_for(pair, "node001.cluster")
    for digest in ("", None):
        pair.calls.clear()
        pair.tamper["prometheus/hw-rules-held"] = lambda real, params: {
            "nodes": [{**entry, "digest": digest} for entry in real["nodes"]]}
        for _ in range(3):
            pair.compare()
        fetched = [path for path, _ in pair.calls].count("prometheus/hw-rules")
        assert fetched == 3, f"listed with digest {digest!r}, asked for {fetched} times in three"
    assert pair.held(pair.here_dir) == []


def test_a_reconcile_counts_the_files_it_retired_rather_than_naming_them_all(
        rig, tmp_path, monkeypatch):
    """
    A reconcile retires a file per node gone from Luna. Its log line names the first of
    them and counts the rest, so it stays readable when a whole rack goes.
    """
    from trixd.plugins.prometheus import backend as prometheus

    backend = _prometheus_rig(tmp_path, monkeypatch, {})
    for number in range(1, 16):
        files.write_yaml(os.path.join(str(tmp_path),
                                      prometheus.HW_RULES.format(host=f"gone{number:02d}")),
                         {"groups": []})
    records = []
    handler = logging.Handler()
    handler.emit = records.append
    level = prometheus.LOGGER.level
    prometheus.LOGGER.addHandler(handler)
    prometheus.LOGGER.setLevel(logging.DEBUG)
    try:
        outcome = backend._reconcile_hw_rules(
            {"node001": {"hostname": "node001.cluster", "group": "compute"}})
    finally:
        prometheus.LOGGER.removeHandler(handler)
        prometheus.LOGGER.setLevel(level)

    said = [record.getMessage() for record in records if "reconciled" in record.getMessage()]
    assert len(outcome["retired"]) == 15 and len(said) == 1, (outcome, said)
    assert "gone01" in said[0] and "gone15" not in said[0] and "5 more" in said[0], \
        f"the line names every file retired: {said[0]}"


def test_two_controllers_generating_one_node_write_the_same_bytes(rig, tmp_path, monkeypatch):
    """
    Prometheus answers a node's parts in no particular order, and each controller asks its
    own. The file does not follow that order, so the same parts give the same digest and
    `differing` in health counts only nodes that differ.
    """
    from trixd.plugins.prometheus import exporters
    from trixd.plugins.prometheus.backend import COMPONENT_LABELS, Backend

    parts = [{**{label: "x" for label in COMPONENT_LABELS}, "description": description}
             for description in ("System Memory", "NVMe disk", "Ethernet interface")]
    backend = Backend()
    monkeypatch.setattr(backend, "settings", lambda: {})
    digests = []
    for controller, answered in (("one", parts), ("two", parts[::-1])):
        monkeypatch.setattr(backend, "_components", lambda host, answered=answered: answered)
        path = str(tmp_path / controller)
        files.write_yaml(path, backend._generate_hw_rules("node001"))
        digests.append(exporters.digest(path))

    assert len({rule["expr"] for rule in _read_yaml_file(str(tmp_path / "one"))
                ["groups"][0]["rules"]}) == 3, "the three parts did not each get a rule"
    assert digests[0] == digests[1], \
        "the same parts answered in another order made a file the peer counts as differing"
