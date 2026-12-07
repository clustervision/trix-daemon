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
What reaches slurm's files, and what comes back off them when slurm refuses it.

slurm answers a reconfigure two ways. It refuses what it cannot parse, loudly, and every
client refuses it too; and it takes a directive whose name is empty in silence, with exit
code zero and nothing on either stream. So the files are gated on the way out and put back
when the refusal comes.
"""

__author__      = "Antoine Schonewille"
__copyright__   = "Copyright 2026, TrinityX [TRIX Daemon]"
__license__     = "GPL"
__version__     = "1.0"
__maintainer__  = "Antoine Schonewille"
__email__       = "antoine.schonewille@clustervision.com"
__status__      = "Production"

import re
import socket
import threading
import time
from types import SimpleNamespace

import pytest

from tests.unit.test_plugins import Ran
from tests.unit.test_slurm_changes import _Said
from trixd.common import logging as trixlog
from trixd.common.errors import BackendFailure

BLOCKS: tuple = ("slurm-nodes.conf", "slurm-partitions.conf", "slurm-gres.conf")

# What a controller running slurm 25.11.5 said when an included file would not parse.
REFUSAL: str = (
    "scontrol: error: _parse_next_key: Parsing error at unrecognized key: "
    "ThisIsNotASlurmOption\n"
    'scontrol: error: "Include" failed in file /etc/slurm/slurm.conf line 10\n'
    "scontrol: fatal: Unable to process configuration file")


def _lay_out(tmp_path) -> dict:
    """
    The three files as a controller has them: the administrator's own lines around an empty
    managed block of ours, which is what the render replaces. Only ones that are not there
    yet, so a second pass over the same directory reads what the first one left.
    """
    paths = {}
    for name in BLOCKS:
        path = tmp_path / name
        paths[name] = str(path)
        if not path.exists():
            path.write_text("# the site's own header\n"
                            "#### TrinityX Managed block start ####\n"
                            "#### TrinityX Managed block end   ####\n"
                            "# and the site's own footer\n", encoding="utf-8")
    return paths


def _slurm(monkeypatch, nodes: dict, tmp_path, codes: tuple = (0,),
           dark: set = frozenset()) -> dict:
    """
    The slurm plugin on Luna, DNS and scontrol, writing real files it renders itself.

    `codes` is what each successive reconfigure answers, the last one standing for the rest,
    so a test can let the written blocks be refused and still say what the restored ones
    meet. The bytes move when the nodes or their groups move, which is the only thing that
    moves them on a controller. Every name resolves but those in `dark`, which the test may
    change between passes.
    """
    from trixd.plugins.slurm import backend as slurm
    from trixd.utils import declarations

    seen = {"ran": [], "looked": [], "dark_at_reconfigure": []}
    paths = _lay_out(tmp_path)
    declarations.write("slurm", "config", "", {
        **slurm.DEFAULT_CONFIG,
        "nodes_file": paths[BLOCKS[0]],
        "partitions_file": paths[BLOCKS[1]],
        "gres_file": paths[BLOCKS[2]]})

    def resolve(host, *args, **kwargs):
        """
        The resolver, refusing the names in `dark` as getaddrinfo does.
        """
        seen["looked"].append(host)
        if host in dark:
            raise socket.gaierror(socket.EAI_NONAME, "Name or service not known")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("10.141.0.1", 0))]

    def reconfigure(argv, **kwargs):
        """
        scontrol, answering this pass's code and slurm's own words with it.
        """
        seen["ran"].append(argv)
        seen["dark_at_reconfigure"].append(sorted(dark))
        code = codes[min(len(seen["ran"]), len(codes)) - 1]
        return Ran("", code, REFUSAL if code else "")

    monkeypatch.setattr(slurm, "luna", lambda: SimpleNamespace(nodes=lambda: nodes))
    monkeypatch.setattr(slurm.shell, "run", reconfigure)
    monkeypatch.setattr(socket, "getaddrinfo", resolve)
    return seen


def _held(tmp_path) -> dict:
    """
    What each managed block holds, with None for one that is not on the disk at all.
    """
    held = {}
    for name in BLOCKS:
        path = tmp_path / name
        held[name] = path.read_bytes() if path.exists() else None
    return held


def test_a_refused_reconfigure_puts_the_previous_slurm_blocks_back(rig, monkeypatch,
                                                                   tmp_path):
    """
    A refused reconfigure left the bytes slurm would not parse on the disk. slurmctld keeps
    the configuration it had, but every client parses these files for itself, so sinfo and
    sbatch fail until they are gone - and they sit on shared storage, where a cold start on
    either controller meets them next.
    """
    from trixd.plugins.slurm.backend import Backend

    _slurm(monkeypatch, {"node001": {"group": "compute"}}, tmp_path)
    assert Backend().render_config()["reconfigured"] is True
    kept = _held(tmp_path)
    assert b"NodeName=node001 # GroupName=compute" in kept[BLOCKS[0]], kept

    seen = _slurm(monkeypatch, {"node001": {"group": "gpu"}}, tmp_path, codes=(1, 0))
    # The disk is read before the failure is. A build without the rollback does not raise at
    # all, and a pytest.raises around the call would then end the test on its own premise
    # instead of on the bytes, which are there to read whichever build this is.
    refused = ""
    try:
        Backend().render_config()
    except BackendFailure as error:
        refused = str(error)

    assert _held(tmp_path) == kept, "the blocks slurm refused were left on the disk"
    assert len(seen["ran"]) == 2, f"the restored blocks were never reconfigured in: {seen}"
    assert "refused the slurm blocks" in refused, f"the render did not fail: {refused!r}"
    assert "ThisIsNotASlurmOption" in refused, f"slurm's own reason is missing: {refused!r}"


def test_a_slurm_file_that_is_not_there_is_refused_whole(rig, monkeypatch, tmp_path):
    """
    A render never creates one of these files: slurm includes whatever is at the path, and
    a gres file a cluster never had is a directive nobody asked for. Named instead, with
    the two files that are there left exactly as they were and no reconfigure over them.
    """
    from trixd.plugins.slurm.backend import Backend

    _slurm(monkeypatch, {"node001": {"group": "compute"}}, tmp_path)
    Backend().render_config()
    kept = _held(tmp_path)

    seen = _slurm(monkeypatch, {"node001": {"group": "gpu"}}, tmp_path)
    (tmp_path / BLOCKS[2]).unlink()  # after the lay-out, which puts back one that is missing
    with pytest.raises(BackendFailure, match="cannot read") as raised:
        Backend().render_config()

    assert BLOCKS[2] in str(raised.value), str(raised.value)
    assert seen["ran"] == [], "slurm was reconfigured over a file that is not there"
    held = _held(tmp_path)
    assert held[BLOCKS[0]] == kept[BLOCKS[0]] and held[BLOCKS[1]] == kept[BLOCKS[1]], held
    assert held[BLOCKS[2]] is None, f"the gres file was created: {held[BLOCKS[2]]!r}"


def test_a_render_slurm_accepts_still_reconfigures(rig, monkeypatch, tmp_path):
    """
    The rollback is for a refusal, and a render slurm takes is untouched by it.
    """
    from trixd.plugins.slurm.backend import Backend

    seen = _slurm(monkeypatch, {"node001": {"group": "compute"}}, tmp_path)
    answer = Backend().render_config()

    assert seen["ran"] == [["/usr/bin/scontrol", "reconfigure"]], seen["ran"]
    assert answer["reconfigured"] is True and answer["changed"] is True, answer
    assert b"NodeName=node001 # GroupName=compute" in _held(tmp_path)[BLOCKS[0]]


def test_an_unchanged_render_does_not_reconfigure_slurm(rig, monkeypatch, tmp_path):
    """
    The comparison that keeps a boot storm from reconfiguring slurm once per node event now
    reads the previous contents rather than their digests, and answers the same question.
    """
    from trixd.plugins.slurm.backend import Backend

    seen = _slurm(monkeypatch, {"node001": {"group": "compute"}}, tmp_path)
    assert Backend().render_config()["changed"] is True
    kept = _held(tmp_path)

    seen["ran"].clear()
    again = Backend().render_config()
    assert seen["ran"] == [], "slurm was reconfigured for blocks that had not changed"
    assert again["changed"] is False and again["reconfigured"] is False, again
    assert _held(tmp_path) == kept, "a second pass over the same nodes moved the bytes"


def test_a_restore_slurm_refuses_as_well_reads_differently(rig, monkeypatch, tmp_path):
    """
    Both sets refused is a worse state than a rollback: slurm and its clients are left on a
    configuration that does not load, and the operator has to be told that instead of being
    told the previous blocks are back.
    """
    from trixd.plugins.slurm.backend import Backend

    _slurm(monkeypatch, {"node001": {"group": "compute"}}, tmp_path)
    Backend().render_config()
    kept = _held(tmp_path)

    seen = _slurm(monkeypatch, {"node001": {"group": "gpu"}}, tmp_path, codes=(1, 1))
    with pytest.raises(BackendFailure) as raised:
        Backend().render_config()

    said = str(raised.value)
    assert len(seen["ran"]) == 2, f"the restored blocks were never reconfigured in: {seen}"
    assert "previous blocks as well" in said, said
    assert "back in place" not in said, f"this still reads as an ordinary rollback: {said}"
    assert _held(tmp_path) == kept


def test_an_entry_slurm_cannot_load_is_left_out(rig, monkeypatch, tmp_path):
    """
    `PartitionName= Nodes=` is accepted with exit code zero and both streams empty, and
    makes a live partition named after the next token on the line, so the reconfigure
    cannot report this class at all. Whitespace inside a name is refused instead, loudly,
    which a rollback would handle - but not emitting it is cheaper than undoing it.
    """
    from trixd.plugins.slurm.backend import Backend

    nodes = {"node001": {"group": "compute"},
             "node002": {"group": ""},
             "node003": {"group": "   "},
             "node004": {"group": "two words"},
             "node 005": {"group": "compute"},
             "": {"group": "compute"},
             "node006": {"group": "gpu"}}
    _slurm(monkeypatch, nodes, tmp_path)
    answer = Backend().render_config()

    wrote = [line for line in _file_names(tmp_path).splitlines()
             if line.startswith(("NodeName=", "NodeSet="))]
    assert wrote == ["NodeName=node001 # GroupName=compute",
                     "NodeName=node006 # GroupName=gpu",
                     "NodeSet=compute Nodes=node001",
                     "NodeSet=gpu Nodes=node006"], wrote
    assert answer["skipped"] == sorted(["", "node 005", "node002", "node003", "node004"]), \
        answer["skipped"]
    assert answer["nodes"] == 2 and answer["reconfigured"] is True, answer


def _render() -> str:
    """
    One render pass; a put-off or a failure is a BackendFailure, kept as its message.
    """
    from trixd.plugins.slurm.backend import Backend

    try:
        Backend().render_config()
    except BackendFailure as error:
        return str(error)
    return ""


def _file_names(tmp_path) -> str:
    """
    The node block as it stands, for a test to read the names in it.
    """
    path = tmp_path / BLOCKS[0]
    return path.read_text(encoding="utf-8") if path.exists() else ""


def test_a_rename_to_a_name_that_does_not_resolve_does_not_reconfigure(rig, monkeypatch,
                                                                        tmp_path):
    """
    slurmctld drops a node whose name it cannot resolve, and Luna puts a new name into DNS
    after trixd has already rendered: the files keep the old name until the new one resolves.
    """
    nodes, dark = {"node001": {"group": "compute"}}, set()
    seen = _slurm(monkeypatch, nodes, tmp_path, dark=dark)
    _render()
    seen["ran"].clear()

    nodes.clear()
    nodes["node002"] = {"group": "compute"}
    dark.add("node002")
    said = _render()

    assert seen["ran"] == [], f"slurm was reconfigured before node002 resolved: {said!r}"
    assert "NodeName=node001 " in _file_names(tmp_path), _file_names(tmp_path)
    assert "node002" in said and "resolve" in said, said


def test_every_reconfigure_runs_while_every_name_resolves(rig, monkeypatch, tmp_path):
    """
    The ticket's order: the rename renders before DNS has the name, and the pass after the
    reload finds the files unchanged, so the one reconfigure has to be the late one.
    """
    nodes, dark = {"node001": {"group": "compute"}}, set()
    seen = _slurm(monkeypatch, nodes, tmp_path, dark=dark)
    _render()

    nodes.clear()
    nodes["node002"] = {"group": "compute"}
    dark.add("node002")
    _render()
    dark.clear()
    _render()
    _render()

    assert all("node002" not in held for held in seen["dark_at_reconfigure"]), \
        f"slurm was reconfigured while node002 did not resolve: {seen['dark_at_reconfigure']}"
    assert len(seen["ran"]) == 2, f"not one reconfigure for the rename: {seen['ran']}"
    assert "NodeName=node002 " in _file_names(tmp_path), _file_names(tmp_path)


def test_a_name_that_never_resolves_is_written_after_the_wait(rig, monkeypatch, tmp_path):
    """
    The wait is bounded: a node that never gets a DNS record holds slurm off for the wait
    and no longer, and the operator is told which one and what to run.
    """
    from trixd.plugins.slurm import backend as slurm

    clock = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    said = _Said()
    trixlog.get("slurm").addHandler(said)
    try:
        seen = _slurm(monkeypatch, {"node009": {"group": "compute"}}, tmp_path,
                      dark={"node009"})
        _render()
        assert seen["ran"] == [], "slurm was reconfigured before the name had a chance"
        clock[0] += getattr(slurm, "RESOLVE_WAIT", 60.0) + 1
        _render()
    finally:
        trixlog.get("slurm").removeHandler(said)

    assert len(seen["ran"]) == 1, f"the wait held slurm off for ever: {seen['ran']}"
    warned = [text for level, text in said.said if level == "WARNING"]
    assert any("node009" in text and "scontrol reconfigure" in text for text in warned), \
        said.said


def _thirteen_dark(monkeypatch) -> list:
    """
    Thirteen new names, none of which resolves, handed to the wait as one pass's answer.
    """
    from trixd.plugins.slurm import backend as slurm

    names = [f"node{number:03d}" for number in range(1, 14)]
    monkeypatch.setattr(slurm, "_unresolved", lambda asked: (list(names), []))
    return names


def test_the_put_off_names_a_few_and_counts_the_rest(rig, monkeypatch):
    """
    The reason a render was put off is one line: the first names and how many more, as
    every other line that lists nodes says it.
    """
    from trixd.core.render.engine import NotNow
    from trixd.plugins.slurm import backend as slurm

    names = _thirteen_dark(monkeypatch)
    with pytest.raises(NotNow) as put_off:
        slurm._resolvable([{"name": name} for name in names], None)

    said = str(put_off.value)
    assert "and 3 more" in said and names[10] not in said, said


def test_the_forced_write_names_a_few_and_counts_the_rest(rig, monkeypatch):
    """
    The warning when the wait runs out is bounded the same way as the put-off before it.
    """
    from trixd.core.render.engine import NotNow
    from trixd.plugins.slurm import backend as slurm

    clock = [1000.0]
    monkeypatch.setattr(time, "monotonic", lambda: clock[0])
    names = _thirteen_dark(monkeypatch)
    fullset = [{"name": name} for name in names]
    said = _Said()
    trixlog.get("slurm").addHandler(said)
    try:
        with pytest.raises(NotNow):
            slurm._resolvable(fullset, None)
        clock[0] += slurm.RESOLVE_WAIT + 1
        slurm._resolvable(fullset, None)
    finally:
        trixlog.get("slurm").removeHandler(said)

    warned = [text for level, text in said.said if level == "WARNING"]
    assert len(warned) == 1, said.said
    assert "and 3 more" in warned[0] and names[10] not in warned[0], warned[0]


def test_many_new_names_wait_for_one_and_reconfigure_once(rig, monkeypatch, tmp_path):
    """
    A burst of creates coalesces into the wait: one name in the dark stops the lookups and
    the render, and once all resolve slurm is reconfigured once for the lot.
    """
    names = [f"node{number:03d}" for number in range(100)]
    nodes, dark = {name: {"group": "compute"} for name in names}, {names[0]}
    seen = _slurm(monkeypatch, nodes, tmp_path, dark=dark)
    real = socket.getaddrinfo

    def slow(host, *args, **kwargs):
        """
        A resolver that answers the dark name at once and the rest a little later.
        """
        if host not in dark:
            time.sleep(0.05)
        return real(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", slow)
    _render()
    assert seen["ran"] == [], "slurm was reconfigured while node000 did not resolve"
    assert len(seen["looked"]) < len(names), "the lookups went on past the first refusal"

    dark.clear()
    _render()
    _render()
    assert len(seen["ran"]) == 1, f"not one reconfigure for the burst: {seen['ran']}"


def test_a_lookup_that_hangs_puts_the_render_off_within_the_budget(rig, monkeypatch,
                                                                    tmp_path):
    """
    The lookups run under the lock every render shares, so a resolver that does not answer
    costs a pass the budget and no more, and counts as a name that does not resolve yet.
    """
    from trixd.plugins.slurm import backend as slurm

    seen = _slurm(monkeypatch, {"node001": {"group": "compute"}}, tmp_path)
    answered = threading.Event()

    def hangs(host, *args, **kwargs):
        """
        A resolver whose server is dark, held until the test lets it go.
        """
        seen["looked"].append(host)
        answered.wait(30)
        raise socket.gaierror(socket.EAI_AGAIN, "Temporary failure in name resolution")

    monkeypatch.setattr(socket, "getaddrinfo", hangs)
    budget = getattr(slurm, "RESOLVE_BUDGET", 2.0)
    started = time.monotonic()
    try:
        _render()
        took = time.monotonic() - started
    finally:
        answered.set()

    assert seen["ran"] == [], "slurm was reconfigured while the lookup had not answered"
    assert took < budget + 1.0, f"the pass took {took:.1f} s against a {budget} s budget"


def test_a_change_with_no_new_name_reconfigures_at_once(rig, monkeypatch, tmp_path):
    """
    A pin rather than a fix test, passing on both builds: a group move or a boot storm names
    nobody new, so it costs no lookup and is not held off.
    """
    nodes, dark = {"node001": {"group": "compute"}}, set()
    seen = _slurm(monkeypatch, nodes, tmp_path, dark=dark)
    _render()
    seen["ran"].clear()
    seen["looked"].clear()

    nodes["node001"] = {"group": "gpu"}
    dark.add("node001")
    _render()

    assert len(seen["ran"]) == 1, f"a group move was held off: {seen['ran']}"
    assert seen["looked"] == [], f"a name already in the file was looked up: {seen['looked']}"


def test_names_that_resolve_slowly_are_written_within_a_few_passes(rig, monkeypatch,
                                                                     tmp_path):
    """
    A pass that runs out of its budget keeps what it confirmed, so thousands of new names
    that all resolve, too slowly for one pass, are written within a few passes and not only
    when the wait runs out.
    """
    from trixd.plugins.slurm import backend as slurm

    names = [f"node{number:04d}" for number in range(4000)]
    seen = _slurm(monkeypatch, {name: {"group": "compute"} for name in names}, tmp_path)
    real, clock = socket.getaddrinfo, time.monotonic
    skew = [0.0]

    def slow(host, *args, **kwargs):
        """
        A resolver that answers every name, 4000 of them in more than one budget.
        """
        time.sleep(0.02)
        return real(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", slow)
    monkeypatch.setattr(time, "monotonic", lambda: clock() + skew[0])
    started, passes = time.monotonic(), 0
    while not seen["ran"] and passes < 6:
        _render()
        passes += 1
        skew[0] += getattr(slurm, "RETRY", 5.0)

    assert seen["ran"], f"4000 resolving names were not written within {passes} passes"
    assert time.monotonic() - started < getattr(slurm, "RESOLVE_WAIT", 60.0), \
        "the names were written only when the wait ran out"
    assert all(f"NodeName={name} " in _file_names(tmp_path) for name in names)


def test_a_dark_resolver_never_holds_more_than_the_resolvers(rig, monkeypatch, tmp_path):
    """
    A lookup that hangs keeps its thread, so pass after pass in a dark resolver has to reuse
    the same few threads rather than leave a new set of them behind every time.
    """
    from trixd.plugins.slurm import backend as slurm

    seen = _slurm(monkeypatch, {f"node{number:03d}": {"group": "compute"}
                                for number in range(100)}, tmp_path)
    answered, counting = threading.Event(), threading.Lock()
    hung, peak = [0], [0]

    def hangs(host, *args, **kwargs):
        """
        A resolver whose server is dark, held until the test lets it go.
        """
        with counting:
            hung[0] += 1
            peak[0] = max(peak[0], hung[0])
        try:
            answered.wait(30)
            raise socket.gaierror(socket.EAI_AGAIN, "Temporary failure in name resolution")
        finally:
            with counting:
                hung[0] -= 1

    monkeypatch.setattr(socket, "getaddrinfo", hangs)
    standing, grown = threading.active_count(), 0
    try:
        for _ in range(3):
            _render()
            grown = max(grown, threading.active_count() - standing)
    finally:
        answered.set()

    resolvers = getattr(slurm, "RESOLVERS", 16)
    assert seen["ran"] == [], "slurm was reconfigured while no lookup had answered"
    assert peak[0] <= resolvers, f"{peak[0]} lookups hung at once, past {resolvers}"
    assert grown <= resolvers, f"{grown} threads were left behind, past {resolvers}"


def test_the_forced_write_names_only_what_did_not_resolve(rig, monkeypatch, tmp_path):
    """
    When the wait runs out, the warning is the operator's list of what to look at: a name
    that resolved in an earlier pass, only slowly, is not on it.
    """
    from trixd.plugins.slurm import backend as slurm

    names = [f"node{number:03d}" for number in range(121)]
    seen = _slurm(monkeypatch, {name: {"group": "compute"} for name in names}, tmp_path)
    real, clock = socket.getaddrinfo, time.monotonic
    answered, skew = threading.Event(), [0.0]

    def slow(host, *args, **kwargs):
        """
        node000 never answers; the rest do, too slowly for one budget.
        """
        if host == "node000":
            answered.wait(30)
            raise socket.gaierror(socket.EAI_AGAIN, "Temporary failure in name resolution")
        time.sleep(0.3)
        return real(host, *args, **kwargs)

    monkeypatch.setattr(socket, "getaddrinfo", slow)
    monkeypatch.setattr(time, "monotonic", lambda: clock() + skew[0])
    said = _Said()
    trixlog.get("slurm").addHandler(said)
    try:
        for _ in range(3):
            _render()
        skew[0] += getattr(slurm, "RESOLVE_WAIT", 60.0) + 1
        _render()
    finally:
        answered.set()
        trixlog.get("slurm").removeHandler(said)

    warned = " ".join(text for level, text in said.said if level == "WARNING")
    assert len(seen["ran"]) == 1, f"the wait did not end in one reconfigure: {seen['ran']}"
    assert "node000" in warned, said.said
    named = sorted(set(re.findall(r"node\d{3}", warned)) - {"node000"})
    assert named == [], f"the warning names {len(named)} name(s) that resolved: {named[:5]}"
