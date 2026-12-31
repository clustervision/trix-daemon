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
Service discovery targets, alert rules and the per-node hardware rules.
"""

__author__      = "Sumit Sharma"
__copyright__   = "Copyright 2026, TrinityX [TRIX Daemon]"
__license__     = "GPL"
__version__     = "1.0"
__maintainer__  = "Sumit Sharma"
__email__       = "sumit.sharma@clustervision.com"
__status__      = "Production"

import copy
import glob
import ipaddress
import json
import os
import re
import shutil
import threading
import time
from collections import Counter

import requests
import urllib3
import yaml

from trixd.common import logging as trixlog
from trixd.common.errors import (BackendFailure, BadRequest, Forbidden, NotFound,
                                 ServiceUnavailable, TrixdError)
from trixd.core.render.engine import current as renders
from trixd.core.replication import peering
from trixd.core.replication.applied import KEPT
from trixd.plugins.luna.client import current as luna
from trixd.plugins.prometheus import exporters
from trixd.utils import declarations, files, tls
from trixd.utils import shell

LOGGER = trixlog.get("prometheus")

urllib3.disable_warnings()

PLUGIN: str = "prometheus"

# What Prometheus accepts as a label name; anything else makes it refuse the whole document.
# The literal words in this plugin's own route paths under /exporters, which an exporter may
# therefore not be called: the one-segment route catches them when a scope is left off.
RESERVED: tuple = ("applied",)

# What closes a decline whose reasons did not all fit in the characters a sender keeps.
MORE: str = " and {count} more"

DEFAULT_CONFIG: dict = {
    "exporters_file": "/trinity/local/trixd/daemon/config/exporters.yaml",
    "rules_directory": "/trinity/local/etc/prometheus_server/rules/",
    "other_targets_directory": "/trinity/local/etc/prometheus_server/file_sd/other",
    "prometheus_url": "https://localhost:9090",
    "reload_command": "systemctl reload prometheus-server",
    # A rule file is briefly stale after its node changes group, and absent() is true while
    # it is, so an alert that fires at once drains a node that was never out. Settable
    # because how long that window is depends on the size of the estate.
    "hw_alert_grace": "5m",
}

# How long an unverified loopback query stays unverified before TLS is tried again. The
# hour is the daemon's cadence for a fallback pass, and it is what a reissued certificate
# waits to take effect; nothing here is worth configuring.
UNVERIFIED_FOR: int = 3600

# Prometheus' own API, which this plugin asks and translates the answers of. Its routes are
# not ours, and they are the same version string this daemon serves its own under.
API: str = "/api/v1"

# Exporter name to the port it answers on. A node is a target once per exporter.
EXPORTERS: dict = {
    "node": 14200,
    "ipmi": 14202,
    "nvidia": 14203,
    "slurm_job": 14207,
    "lshw": 14208,
}

GENERIC_RULES: str = "trix.generic.rules"
SERVICE_RULES: str = "trix.service.rules"
# The scrape targets that are not Luna's: the declaration they are held under, and the
# file_sd document they are written to. The directory is Prometheus' own `other_nodes`
# job, so a site's own files sit beside this one and are left alone.
OTHER_TARGETS: str = "other"
OTHER_TARGETS_FILE: str = "trix.other.yml"
HW_RULES: str = "trix.hw.{host}.rules"
# libyaml's safe loader where it is installed: the same documents, an order of magnitude
# faster, which is what a reconcile over every node's file needs.
SAFE_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
# A node or host name as Luna holds it; it ends up in a file name, so nothing else passes.
NODE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
SETTINGS_FILE: str = "rules_settings.yaml"
# How many copies of one node's rule file are kept under backup/. One is taken per write and
# none was ever discarded, so the directory grows with every boot of every node until it fills
# the filesystem; what a rollback reaches for is the last few.
KEEP_COPIES: int = 10

# What one pass takes from a peer, in bytes and in files. A rule file is a few kilobytes
# and its line in the list of names a few dozen bytes, so neither bound is met by a real
# estate; an estate found missing as a whole arrives over several passes.
PEER_FILE_LIMIT: int = 1 << 20
PEER_LIST_LIMIT: int = 16 << 20
PEER_FILES_PER_PASS: int = 200

# The hardware rules take the shape Luna's generator gave them, so a file written by
# either daemon reads the same: this metric, these labels, this alert and group.
HW_METRIC: str = "lshw_device"
HW_GROUP: str = "trinityx_hw"
HW_ALERT: str = "MissingHardwareComponent"
HW_CLASSES: str = "processor|memory|disk|network|display"
# The parts an inventory of one node lists, by the id lshw gives them.
HW_PARTS: str = "(cpu|display|network|disk|bank)(:.*)?"
# How far back a name counts as held, and how many of them one answer carries: a label
# can have a value per job.
LISTED_SINCE: int = 3600
LISTED: int = 10000
# An expression of a caller's own is asked over a window and a step fixed here, so the
# caller chooses the expression and nothing else.
QUERY_SPAN: int = 300
QUERY_STEP: int = 15
# Prometheus gives up before whoever waits for this daemon does.
QUERY_SECONDS: int = 8
# What is read of the answer, which is held in memory, and the series passed on.
QUERY_BYTES: int = 4 << 20
QUERY_SERIES: int = 50
# What Prometheus calls an expression it will not or cannot answer; any other error is
# its own trouble.
QUERY_MISTAKES: tuple = ("bad_data", "execution", "timeout", "canceled")
# What a hardware rule carries, as this daemon and Luna's generator write one.
HW_RULE_KEYS: frozenset = frozenset(("alert", "expr", "for", "labels", "annotations"))
HW_DESCRIPTION: str = ("Hardware component {{ $labels.class }} with {{ $labels.product }} "
                       "{{ $labels.vendor }} {{ $labels.serial }} is missing.")
COMPONENT_LABELS: tuple = ("hostname", "luna_group", "class", "description", "product",
                           "vendor", "serial")
# InfiniBand reports no serial, so those rules select on one label fewer.
INFINIBAND_LABELS: tuple = COMPONENT_LABELS[:-1]
# Matchers on these labels say which node a rule is about; the others name the part.
NODE_LABELS: tuple = ("hostname", "luna_group")
# One label matcher inside a selector: name, operator, quoted value with escapes.
MATCHER = re.compile(r'(\w+)\s*(=~|!~|!=|=)\s*"((?:[^"\\]|\\.)*)"')
# A selector is read matcher by matcher rather than matched as a whole, because a brace and a
# comma are ordinary characters inside a quoted value: {3,} in a matcher's regex is a bounded
# repetition, not the end of the selector.
# The separators before one matcher and its name and operator, in one step: the scan pays
# for this per matcher, over every rule of every node's file.
MATCHER_HEAD = re.compile(r"[\s,]*(\w+)\s*(?:=~|!~|!=|=)\s*")
# What stands between two matchers, and the space around them.
SEPARATORS = re.compile(r"[\s,]*")
# A quoted value, by its opening quote. PromQL takes all three; a backtick string is raw, so
# a backslash in one is a character rather than an escape.
STRINGS: dict = {'"': re.compile(r'"(?:[^"\\]|\\.)*"'),
                 "'": re.compile(r"'(?:[^'\\]|\\.)*'"),
                 "`": re.compile(r"`[^`]*`")}
# Where the next selector or string can begin, so the scan steps to it rather than through
# every character before it.
OPENINGS = re.compile("[{" + re.escape("".join(STRINGS)) + "]")
# Prometheus's own checker, which ships beside it. Where it lands depends on how Prometheus
# was installed - the package puts it in /usr/bin, a tarball in /usr/local/bin - so both are
# looked at before PATH. A cluster without it loses the check, not the write.
PROMTOOL: tuple = ("/usr/bin/promtool", "/usr/local/bin/promtool")
# Said once when promtool is not installed, rather than on every write.
_said_no_promtool: bool = False


def _promtool_refuses(paths: list, text: str = "") -> str:
    """
    What promtool says is wrong with a set of rule files, or with rules given as text, or
    empty when it takes them all.

    One call for the whole set: it is a fork of a Go binary, around 35 ms before it reads
    anything, so one per file is a cost multiplied by the number of nodes.

    Where promtool is not installed nothing is checked and it is said once. It does not ship
    everywhere, and a cluster without it should lose the check rather than the reload - the
    in-process check at write time is what holds in that case, and it covers the values that
    come off a node, which is the half that varies.
    """
    global _said_no_promtool
    if not paths and not text:
        return ""
    tool = next((candidate for candidate in PROMTOOL if os.path.isfile(candidate)),
                shutil.which("promtool"))
    if not tool:
        if not _said_no_promtool:
            _said_no_promtool = True
            LOGGER.warning("promtool is not installed, so the rule files are not checked "
                           "before a reload; what is written is still checked in process")
        return ""
    result = shell.run([tool, "check", "rules", *paths], check=False, secret_input=text)
    if result.ok:
        return ""
    return (result.err or result.out or "promtool refused the rules").strip()[:500]


def _past_string(text: str, start: int) -> int:
    """
    Where the quoted value that opens here ends, or -1 when nothing closes it.
    """
    found = STRINGS[text[start]].match(text, start)
    return found.end() if found else -1


def _past_matcher(text: str, start: int) -> int:
    """
    Where the label matcher that starts here ends, or -1 when this is not one.

    Its value is read as a string rather than up to the next comma or brace, because both
    are ordinary inside one and a matcher's regex is where they turn up.
    """
    head = MATCHER_HEAD.match(text, start)
    if head is None or head.end() >= len(text) or text[head.end()] not in STRINGS:
        return -1
    return _past_string(text, head.end())


def _selector(text: str, start: int) -> tuple:
    """
    What no matcher accounts for inside the selector opened just before start, and where
    that selector ended.
    """
    leftover, position = [], start
    while position < len(text):
        ended = _past_matcher(text, position)
        if ended >= 0:
            position = ended
            continue
        position = SEPARATORS.match(text, position).end()
        if position >= len(text):
            break
        if text[position] == "}":
            return ", ".join(leftover), position + 1
        # Not a matcher, so this reads to the next separator as text nothing accounts for:
        # a value that closed its quote early leaves the rest of itself here.
        run = position
        while position < len(text) and text[position] not in ",}":
            position += 1
        leftover.append(text[run:position].strip())
    return ", ".join(leftover), len(text)


def unaccounted(expr: str) -> str:
    """
    What is left inside a selector once its matchers have been read, which is nothing when
    every value is escaped.

    A value that closes its quote early leaves the rest of itself behind as text no matcher
    accounts for, and that is exactly what Prometheus refuses. Counting the matchers does
    not catch it: the pattern re-synchronises, so a broken selector still parses as the
    right number of them, each truncated.

    The braces are found by scanning, because a brace is ordinary inside a quoted value -
    a bounded repetition in a matcher's regex, a vendor's product string, or a string
    argument to label_replace outside any selector at all.
    """
    text = expr or ""
    position = 0
    while True:
        opening = OPENINGS.search(text, position)
        if opening is None:
            return ""
        position = opening.start()
        if text[position] != "{":
            # A string outside any selector, whose braces and commas are no more structural
            # than those inside a value. Unterminated, nothing after it can be read.
            position = _past_string(text, position)
            if position < 0:
                return ""
            continue
        left, position = _selector(text, position + 1)
        if left:
            return left[:120]


def _refuse_unparsable(document, what: str) -> None:
    """
    Refuse a document whose selectors do not hold together, before anything is written.
    """
    for group in (document or {}).get("groups") or []:
        for rule in group.get("rules") or []:
            left = unaccounted(str(rule.get("expr") or ""))
            if left:
                raise BackendFailure(
                    f"{what} will not be written: a selector carries {left!r} outside any "
                    f"label matcher, which is what a value that closes its quote early "
                    f"leaves behind")


class NotHwRules(BackendFailure):
    """
    A peer's file is refused for what it says, which asking for it again does not change.
    """


def _peer_document(held, host: str):
    """
    The document a peer's answer carries for the host asked for.

    An answer that carries none is refused as a failure of that answer, never of the file:
    the peer may have let go of the file since it listed it, and holds it again later
    under the digest it listed. Only a document that is there can be refused for what it
    says.
    """
    found = held.get("nodes") if isinstance(held, dict) else None
    entry = found[0] if isinstance(found, list) and len(found) == 1 else None
    if not isinstance(entry, dict) or entry.get("node") != host or entry.get("document") is None:
        raise BackendFailure("the peer did not answer with the file asked for, so it is "
                             "asked again at the next pass")
    return entry["document"]


def _plain(held) -> bool:
    """
    Whether this is nothing, or names with plain values, as a rule's labels and
    annotations are.
    """
    return held is None or (isinstance(held, dict) and all(
        isinstance(key, str) and isinstance(value, (str, bool, int, float))
        for key, value in held.items()))


def _hw_rule(rule) -> bool:
    """
    Whether this is one hardware rule as either daemon writes it: this alert, on this
    metric alone, selecting a host by name, and no field Prometheus would refuse.
    """
    opening = f"absent({HW_METRIC}{{"
    expr = rule.get("expr") if isinstance(rule, dict) else None
    return (isinstance(expr, str) and set(rule) <= HW_RULE_KEYS
            and rule.get("alert") == HW_ALERT and isinstance(rule.get("for", ""), str)
            and _plain(rule.get("labels")) and _plain(rule.get("annotations"))
            and expr.startswith(opening) and expr.endswith(")")
            and _selector(expr, len(opening)) == ("", len(expr) - 1)
            and any(found.group(1) == "hostname" and found.group(2) == "="
                    for found in MATCHER.finditer(expr)))


def _refuse_not_hw_rules(document) -> None:
    """
    Refuse a document that is not one node's hardware rules. It comes from another
    controller and Prometheus loads what is written here as it stands, where one file it
    will not take costs every later reload.
    """
    groups = document.get("groups") if isinstance(document, dict) else None
    sound = isinstance(groups, list) and bool(groups) and set(document) == {"groups"}
    for group in groups if sound else []:
        sound = (sound and isinstance(group, dict) and set(group) == {"name", "rules"}
                 and isinstance(group["name"], str) and isinstance(group["rules"], list)
                 and bool(group["rules"]) and all(_hw_rule(rule) for rule in group["rules"]))
    if not sound:
        raise NotHwRules("what the peer holds is not a hardware rule file as this "
                         "daemon writes one, so it is not copied")


def _refuse_untargetable(document) -> None:
    """
    Refuse a target document Prometheus would not take, before it is stored.

    Refused at the store rather than at the write, as the rules are: the declaration
    replicates, so a document this controller will not write reaches the peer as well.

    Strict about what a group carries and about the type of every value in it, because
    file_sd reads the file with known fields and string values only: one entry it cannot
    read costs the whole file, and Prometheus then goes on scraping what it already had.
    """
    entries = (document or {}).get("targets")
    if not isinstance(entries, list):
        raise BadRequest("targets is the list of target groups to scrape")
    for entry in entries:
        if not isinstance(entry, dict):
            raise BadRequest("a target group is an object carrying targets and labels")
        unknown = sorted(set(entry) - {"targets", "labels"})
        if unknown:
            raise BadRequest(f"a target group carries targets and labels, not {unknown}")
        addresses = entry.get("targets")
        if not isinstance(addresses, list):
            raise BadRequest("the targets of a group are a list of addresses to scrape")
        for address in addresses:
            if not isinstance(address, str) or not address.strip():
                raise BadRequest(f"{address!r} does not name a host to scrape")
        labels = entry.get("labels") or {}
        if not isinstance(labels, dict):
            raise BadRequest("the labels of a group are a name and a value each")
        for key, value in labels.items():
            if not isinstance(key, str) or not exporters.LABEL_NAME.fullmatch(key):
                raise BadRequest(f"Prometheus will not accept the label {key!r}")
            if not isinstance(value, str):
                raise BadRequest(f"the label {key} is {type(value).__name__}; a label "
                                 f"value Prometheus takes is a string")


def quoted(value) -> str:
    """
    One label value as PromQL takes it, inside the double quotes the caller writes.

    Hardware strings come off the node and carry whatever the vendor wrote: an inch mark in
    a disk's product string is ordinary. Interpolated raw it closes the quote early, and
    Prometheus then refuses the whole rule file, aborts the reload and goes on serving its
    previous configuration - so every later rule change is silently not applied while this
    daemon reports success. MATCHER above already reads escapes back, so the reader was
    always expecting this; only the writers were not doing it.
    """
    text = str(value).replace("\\", "\\\\").replace('"', '\\"')
    return text.replace("\n", "\\n").replace("\r", "\\r").replace("\t", "\\t")


def _not_applied(declined: list, total: int) -> str:
    """
    Why a batch did not fully apply, built to the characters a sender keeps of it.

    Reasons are counted and the commonest goes first, because one of them names the node it
    is about: a cause shared by a thousand nodes would otherwise be crowded out by a
    thousand sentences that each name one. What does not fit is said as a number.
    """
    tally = Counter(str(item.get("message") or "declined") for item in declined)
    said = f"{len(declined)} of {total}:"
    for index, (reason, count) in enumerate(tally.most_common()):
        piece = reason if count == 1 else f"{count}x {reason}"
        piece = ("; " if index else " ") + piece
        # The tail's own characters are held back while a reason is still to come. One
        # reason can be longer than the whole budget - a transport error is - so the first
        # is cut here rather than past the end, which took the tail with it.
        room = KEPT - len(said) - (len(MORE) if index + 1 < len(tally) else 0)
        if len(piece) > room:
            if index:
                said += MORE.format(count=len(tally) - index)
                break
            piece = piece[:room]
        said += piece
    return said[:KEPT]


class Backend:
    """
    One writer of the Prometheus configuration.
    """

    def __init__(self) -> None:
        """
        No hardware file seen yet, and nothing written waiting to be checked.
        """
        # Rule files written since the last reload, which is what promtool is given. Held
        # under a lock: the writers are request threads and the reload runs on whichever of
        # them took the ticket.
        self.pending_check: set = set()
        self.pending_lock = threading.Lock()
        # path -> (mtime, size, hostname, group) of a file as last read or written here, so a
        # reconcile with nothing to change reads no file: at a thousand nodes, the parse is
        # the whole cost.
        self.seen: dict = {}
        # Rule files the reconcile retired because Luna did not name their node. A rename
        # can be undone at Luna before its hook has run, and that hook needs the file back.
        self.reconciled_away: set = set()
        # The last host asked of a peer by a pass that could not take every file it found,
        # so the next one carries on behind it rather than meeting the same files first.
        self.peer_resume: str = ""
        # By peer, the files not taken at the last pass: host -> (the digest the peer
        # listed, why). Said once each, and one refused for what it says is not asked for
        # again until its digest moves. Replaced every pass, so it holds only what is
        # still lacking; in memory, so an upgraded check looks at every file afresh.
        self.peer_refused: dict = {}
        # Where Prometheus really answered, when that differs from the configured scheme.
        self.prometheus_url: str = ""
        # When the loopback last failed to verify, so that it is asked unverified until the
        # hour is out rather than per query. It says nothing about any other address.
        self.unverified_from: float = 0.0

    # ---------------------------------------------------------------- config

    def config(self, body: dict = None) -> dict:
        """
        Where this plugin writes and what it reloads.
        """
        if body:
            return declarations.merge(PLUGIN, "config", "", body, DEFAULT_CONFIG)
        return declarations.read(PLUGIN, "config", "", DEFAULT_CONFIG)

    def _config(self) -> dict:
        """
        The stored configuration, with the shipped defaults under it.
        """
        return declarations.read(PLUGIN, "config", "", DEFAULT_CONFIG)

    def _rules_dir(self) -> str:
        """
        Where the rule files are written on this controller.
        """
        return self._config().get("rules_directory", DEFAULT_CONFIG["rules_directory"])

    # ---------------------------------------------------------------- rules

    def rules(self, body: dict = None) -> dict:
        """
        The generic and service alert rules, as documents rather than files.
        """
        if body:
            # Refused before it is stored, not when the files are written: the declaration
            # table replicates, so a document the writer refuses would reach the peer as
            # well and leave every later render raising here instead of reaching the
            # hardware reconcile below it - on both controllers, until someone sends this
            # again.
            _refuse_unparsable(body, "the rules sent")
            names = Counter(str(group.get("name")) for group in body.get("groups") or [])
            repeated = sorted(name for name, count in names.items() if count > 1)
            if repeated:
                raise BadRequest(f"the rules sent name the group {', '.join(repeated)} more "
                                 f"than once, and Prometheus refuses a file that does")
            refused = _promtool_refuses([], yaml.safe_dump(body))
            if refused:
                raise BadRequest(f"Prometheus does not take these rules, so nothing was "
                                 f"stored: {refused}")
            stored = declarations.write(PLUGIN, "rules", "", body)
            self._write_rule_documents(stored)
            self.reload_or_fail("rules written")
            return stored
        held = declarations.read(PLUGIN, "rules", "", None)
        return held if held is not None else self._read_rule_files()

    def _read_rule_files(self) -> dict:
        """
        What the two files hold as one document, so the first PATCH builds on them.
        """
        found = []
        for filename in (GENERIC_RULES, SERVICE_RULES):
            path = os.path.join(self._rules_dir(), filename)
            try:
                document = _read_yaml(path)
            except FileNotFoundError:
                continue
            except (OSError, ValueError, yaml.YAMLError) as error:
                raise BackendFailure(f"the rule file {path} cannot be read, so the rules "
                                     f"are not answered: {error}") from None
            groups = document.get("groups", "") if isinstance(document, dict) else ""
            groups = [] if groups is None else groups
            if not (isinstance(groups, list) and all(
                    isinstance(group, dict) and isinstance(group.get("name"), str)
                    and isinstance(group.get("rules") or [], list) for group in groups)):
                raise BackendFailure(f"the rule file {path} is not a rules document, so "
                                     f"the rules are not answered")
            found.extend((filename, group) for group in groups)
        taken = {group["name"] for _, group in found}
        answer = []
        for filename, group in found:
            name = group["name"]
            # Luna and the installer name the group alike in both files, and the name is
            # what sends a group back to the service file.
            if filename == SERVICE_RULES and not name.startswith("service"):
                name = f"service_{name}"
                while name in taken:
                    name += "_"
                taken.add(name)
            answer.append({**group, "name": name})
        return {"groups": answer}

    def settings(self, body: dict = None) -> dict:
        """
        The settings the hardware rules are generated from.
        """
        if body:
            stored = declarations.write(PLUGIN, "settings", "", body)
            self._write_settings(stored)
            return stored
        held = declarations.read(PLUGIN, "settings", "", None)
        if held is not None:
            return held
        return {"settings": self._read_settings_file()}

    # ------------------------------------------------------------- targets

    def other_targets(self, body: dict = None) -> dict:
        """
        The scrape targets that are no node or controller Luna holds.
        """
        if body:
            _refuse_untargetable(body)
            stored = declarations.write(PLUGIN, "targets", OTHER_TARGETS, body)
            self._write_other_targets(stored)
            return stored
        return declarations.read(PLUGIN, "targets", OTHER_TARGETS, {"targets": []})

    # ------------------------------------------------------------- hardware

    def get_hw_rules(self, node: str) -> dict:
        """
        What is currently held for one node.
        """
        paths = self._hw_paths(node)
        if not paths:
            raise NotFound(f"no hardware rules held for {node}")
        return _read_yaml(paths[0])

    def import_hw_rules(self, node: str, body: dict = None, caller=None) -> dict:
        """
        Generate this node's rule file from what Prometheus knows about it. The
        node asks for this itself after boot, with a token scoped to itself.
        """
        # The node the token was minted for, not the name in the path: the gate binds the
        # two by short name alone, so the rest of the path is the caller's own spelling,
        # and where Luna no longer holds the node that spelling becomes a file name.
        # Luna is not asked whether it still holds the node: a boot storm is the likely event and
        # would pay for every call made here, while a node Luna has dropped is rare and its file
        # is retired by the hourly reconcile anyway.
        own = getattr(getattr(caller, "claims", None), "node", "")
        # The other controller is handed the path alone, so a spelling that is not this
        # node's would be written there as another node's. Only a path spelled otherwise
        # costs the lookup.
        if own and node != own and _luna_node(node)[0] != own:
            raise Forbidden(f"{node} is not the node this token is for")
        node = own or node
        written = self._write_hw_rules(node, body or {})
        # A node that rebooted unchanged costs no write and no reload: a boot storm of
        # thousands of nodes reloads Prometheus only for the ones that changed.
        if written["changed"] or self._check_outstanding(written["hostname"]):
            self.reload_or_fail(f"rules written for {node}")
        return written

    def set_hw_rules(self, body: dict = None) -> dict:
        """
        Several nodes at once, as alertx's save-nodes asks: regenerate (force), or set
        whether a node's alerts count for health (nhc) and fire at all (disabled).
        """
        entries = [(entry or {}, str((entry or {}).get("node") or ""))
                   for entry in (body or {}).get("nodes") or []]
        # Every name is read before the first write. Refused from inside the loop below, the
        # entries ahead of the bad one are already written and the reload at the end never
        # runs: files Prometheus has not been told about, under an answer saying the batch
        # was refused.
        for _, node in entries:
            if not NODE_NAME.fullmatch(node):
                raise BadRequest(f"{node or 'an entry'} does not name a node")
        results = []
        for entry, node in entries:
            if _luna_node(node)[1] is None:
                results.append({"node": node, "ok": False, "message": "not a node Luna knows"})
                continue
            try:
                results.append({"node": node, "ok": True, **self._write_hw_rules(node, entry)})
            except TrixdError as error:
                results.append({"node": node, "ok": False, "message": error.message})
        # One reload for the lot, not one per node, and none when nothing changed.
        changed = [item["node"] for item in results if item.get("changed")
                   or self._check_outstanding(item.get("hostname") or "")]
        if changed:
            self.reload_or_fail(f"rules written for {len(changed)} node(s)")
        declined = [item for item in results if not item.get("ok")]
        if declined:
            # `skipped` is the reserved key a replicating sender reads to see what did not
            # land. The per-node list is this endpoint's own shape and the sender does not
            # read it, so nodes a peer could not write were recorded there as applied.
            return {"nodes": results,
                    "skipped": _not_applied(declined, len(results))}
        return {"nodes": results}

    def list_hw_rules(self, request=None) -> dict:
        """
        Every node's hardware rules, or those of ?nodes=a,b, as Luna's export answers them;
        ?detail=no leaves the documents out. A node asked for and not held says so.
        """
        query = request.query_params if request is not None else {}
        asked = [name for name in str(query.get("nodes", "")).split(",") if name]
        detail = str(query.get("detail", "yes")).lower() not in ("0", "no", "false")
        pattern = os.path.join(self._rules_dir(), HW_RULES.format(host="*"))
        held = {_hw_host(path): path for path in sorted(glob.glob(pattern))}
        answer = []
        for host in (asked or sorted(held)):
            # A file under the name asked for is the whole answer. Where there is none, the
            # node is resolved as every other route resolves it - by the names Luna holds
            # for it - so a node whose name and hostname differ in their short form is no
            # longer listed as holding nothing while its rules sit on disk and the route
            # for one node serves them. Only a name asked for and not on disk costs that
            # lookup: the estate pass reads the file names and asks Luna nothing.
            path = held.get(host)
            if path is None:
                found = self._hw_paths(host)
                path = found[0] if found else ""
            if not path:
                answer.append({"node": host, "exists": False})
                continue
            document = _read_yaml(path)
            rules = [rule for group in document.get("groups", [])
                     for rule in group.get("rules", [])]
            entry = {"node": host, "exists": True, "rules": len(rules)}
            if detail:
                entry["document"] = document
            answer.append(entry)
        return {"nodes": answer}

    def _hw_digests(self) -> dict:
        """
        A digest of each hardware rule file's bytes, by the host its name carries. No
        file is parsed, which is what lets a pass over the whole estate stay cheap.
        """
        pattern = os.path.join(self._rules_dir(), HW_RULES.format(host="*"))
        return {_hw_host(path): exporters.digest(path) for path in glob.glob(pattern)}

    def held_hw_rules(self) -> dict:
        """
        Which hardware rule files are held here, for a peer comparing its own against them.
        """
        return {"nodes": [{"node": host, "digest": digest}
                          for host, digest in sorted(self._hw_digests().items())]}

    def hw_rules_from(self, peer: str, halted=None) -> dict:
        """
        Write the rule files a peer holds and this controller lacks, and count the ones
        both hold that differ. None where the peer does not serve its list of them.

        Copied, never generated: a file records the parts a node had when it was made, so
        one generated now would carry no alert for a part that has failed since. A file
        both hold is never touched for the same reason, so one that differs is only counted:
        the rules are written in one order, which leaves a difference meaning the two
        controllers generated from different data.

        `halted` answers whether to stop, and is asked between files: a daemon shutting
        down is not kept waiting for the rest of a pass.
        """
        listed = peering.read(peer, f"{PLUGIN}/hw-rules-held", PEER_LIST_LIMIT)
        if listed is None:
            return None
        entries = listed.get("nodes") if isinstance(listed, dict) else None
        if not isinstance(entries, list):
            raise BackendFailure(f"{peer} answered its hardware rule files in a shape this "
                                 f"controller cannot read")
        theirs = {entry["node"]: entry.get("digest") for entry in entries
                  if isinstance(entry, dict) and isinstance(entry.get("node"), str)
                  and NODE_NAME.fullmatch(entry["node"])}
        ours = self._hw_digests()
        lacking = set(theirs) - set(ours)
        takable = self._takable(lacking, ours)
        # What was not taken before and is still lacking. A file refused for what it says
        # stays refused while the peer lists the same digest for it, and is not asked for.
        before = {host: held for host, held in self.peer_refused.get(peer, {}).items()
                  if host in takable}
        refused = {host: held for host, held in before.items()
                   if theirs[host] and held == (theirs[host], NotHwRules.__name__)}
        asked = sorted(set(takable) - set(refused))
        ordered = ([host for host in asked if host > self.peer_resume]
                   + [host for host in asked if host <= self.peer_resume])
        copied, tried, said, why = 0, 0, 0, ""
        for host in ordered[:PEER_FILES_PER_PASS]:
            if halted is not None and halted():
                break
            tried += 1
            target = os.path.join(self._rules_dir(), HW_RULES.format(host=host))
            try:
                document = _peer_document(peering.read(
                    peer, f"{PLUGIN}/hw-rules", PEER_FILE_LIMIT, {"nodes": host}), host)
                _refuse_not_hw_rules(document)
                _relabel_document(document, takable[host])
                self._write_rules(target, document, fresh=True)
            except requests.RequestException as error:
                # The peer stopped answering part way: what is left waits for the next
                # pass rather than costing a timeout each.
                said, why = said + 1, str(error)
                break
            except Exception as error:
                # One file that cannot be taken must not keep the others from arriving. A
                # file that is there now is the node having asked for its own meanwhile,
                # and that one stands.
                if not os.path.isfile(target):
                    refused[host] = (theirs[host], type(error).__name__)
                    if before.get(host) != refused[host]:
                        said, why = said + 1, getattr(error, "message", str(error))
                continue
            self.seen[target] = _stamp(target, takable[host])
            copied += 1
        waiting = ordered[tried:]
        self.peer_resume = ordered[tried - 1] if waiting and tried else ""
        # One not reached this pass keeps what was said of it, so it is not said again.
        self.peer_refused[peer] = {**{host: before[host] for host in waiting if host in before},
                                   **refused}
        answer = {"copied": copied, "refused": len(self.peer_refused[peer]),
                  "lacking": len(lacking) - copied,
                  "differing": len([host for host in ours
                                    if host in theirs and theirs[host] != ours[host]])}
        if copied:
            answer["reloaded"] = self.reload_reported()
        if copied or said:
            say = LOGGER.warning if said else LOGGER.info
            say("hardware rules from %s: %d copied, %d not taken%s, %d left for a later pass",
                peer, copied, said, f" ({why[:200]})" if why else "", len(waiting))
        return answer

    def _takable(self, lacking: set, ours: dict) -> dict:
        """
        Which of the files a peer holds may be written here, each with the host and group
        its rules are to carry.

        Only for a node Luna holds here, under the hostname Luna gives it, with nothing
        held under either of that node's names, which is what _hw_paths answers by. So a
        node that is gone does not come back because a peer has yet to retire its file,
        and a name two nodes answer to takes nothing. Luna is asked only when there is
        something to take: a pair that agrees costs the two lists and nothing else.
        """
        nodes = luna().nodes() if lacking else {}
        by_host, _ = _by_host(nodes)
        takable = {}
        for host in lacking & set(by_host):
            names = _file_hosts(by_host[host], nodes[by_host[host]])
            if names[0] == host and not set(names) & set(ours):
                takable[host] = {"hostname": host,
                                 "luna_group": nodes[by_host[host]].get("group") or ""}
        return takable

    def _write_hw_rules(self, node: str, body: dict) -> dict:
        """
        Write one node's rule file, generated afresh when asked or when there is none.
        """
        paths = self._hw_paths(node)
        before = _read_yaml(paths[0]) if paths else None
        stale = []
        if paths and not body.get("force"):
            # Copied rather than parsed a second time. Two independent documents are needed
            # - the one below is mutated in place and compared against `before` - but a
            # parse of one node's file costs an order of magnitude more than the copy, and
            # this is paid once per node on every boot.
            path, document = paths[0], copy.deepcopy(before)
        else:
            host = self._host_of(node)
            path = os.path.join(self._rules_dir(), HW_RULES.format(host=host))
            document = self._generate_hw_rules(host)
            # Written under the name Luna resolves now, which is not the name the files it
            # matched carry. Left where they are, Prometheus loads the whole glob and both
            # fire - the one left behind still selecting the group the node has left.
            stale = [found for found in paths if found != path]

        for group in document.get("groups", []):
            for rule in group.get("rules", []):
                labels = rule.setdefault("labels", {})
                if body.get("nhc") is not None:
                    labels["nhc"] = bool(body["nhc"])
                if body.get("disabled") is not None:
                    labels["disabled"] = bool(body["disabled"])

        count = sum(len(group.get("rules", [])) for group in document.get("groups", []))
        # The clause above is true whenever the hostname file exists, which is also when a
        # second file can be found beside it: unchanged is not the answer while one of them
        # is a duplicate still in the glob Prometheus loads.
        if before is not None and document == before and paths[0] == path and not stale:
            return {"hostname": _hw_host(path), "rules": count, "changed": False}
        if os.path.isfile(path):
            self._keep_copy(path)
        self._write_rules(path, document)
        # After the write, never before it: a generate that raises must not leave the node
        # with no rule file at all.
        for found in stale:
            self._retire(found)
        LOGGER.info("hardware rules written for %s at %s", node, path)
        return {"hostname": _hw_host(path), "rules": count, "changed": True}

    def _keep_copy(self, path: str) -> str:
        """
        A copy of a rule file under backup/ before it is overwritten, as Luna keeps one.
        """
        backup = os.path.join(self._rules_dir(), "backup")
        os.makedirs(backup, exist_ok=True)
        kept = os.path.join(backup, f"{os.path.basename(path)}.{time.strftime('%Y%m%d-%H%M%S')}")
        shutil.copy2(path, kept)
        _prune_copies(backup, os.path.basename(path))
        return kept

    def _write_rules(self, path: str, document, fresh: bool = False) -> str:
        """
        Write a rule file, refusing one whose selectors do not hold together, and with
        `fresh` one whose name is taken.

        Every rule file this plugin writes goes through here, and the check is in-process on
        purpose. This runs once per node: a fork of promtool and a second durable write
        here would be ~35 ms and an fsync each, which is nothing at four nodes and is a
        thousand of each in a boot storm, on the request threads and inside the reconcile
        pass that has to return to idle. What promtool adds beyond this is the same for
        every node, so it is paid once per reload instead - see _reload_now.
        """
        _refuse_unparsable(document, f"the rules for {os.path.basename(path)}")
        written = files.write_yaml(path, document, fresh=fresh)
        with self.pending_lock:
            self.pending_check.add(path)
        return written

    def _check_outstanding(self, host: str) -> bool:
        """
        Whether this host's rule file is still waiting for promtool to take it.

        A file promtool refused is on disk and unchanged, so the writes that follow it find
        nothing to do and ask for no reload: without this the node's own retry answers that
        its rules are in place while Prometheus is refusing them.
        """
        path = os.path.join(self._rules_dir(), HW_RULES.format(host=host))
        with self.pending_lock:
            return path in self.pending_check

    def repair_hw_rules(self, node: str, was: str = "") -> dict:
        """
        Make the files that name a node carry the host and group Luna holds for it now;
        was is the name they were written under, when the node has just been renamed.
        """
        record = _luna_node(node)[1]
        if record is None:
            LOGGER.info("hardware rules for %s%s: skipped (not in Luna), Luna does not hold %s now",
                        node, f" (renamed from {was})" if was else "", node)
            return {"node": node, "skipped": "not in Luna"}
        host = record.get("hostname") or node
        want = {"hostname": host, "luna_group": record.get("group") or ""}
        target = os.path.join(self._rules_dir(), HW_RULES.format(host=host))
        paths = (self._hw_paths(was) + self._hw_paths(node)) if was else self._hw_paths(node)
        # The file under the name this node answers to now. _hw_paths does not return it
        # when a file under the name asked for exists, because an exact match is the whole
        # answer there - and here the name asked for is the node's while the file is written
        # under its hostname. Without this, a repair discards the older file as superseded
        # and never looks at the live one, so a relabel that was due silently does not
        # happen and the node's alerts go on matching a group it has left.
        if os.path.isfile(target) and target not in paths:
            paths.append(target)
        if was and not paths:
            # Luna can hold either name again before the hook for it runs, and a reconcile in
            # between retires the file under it. Only one the reconcile took.
            names = [name for name in self.reconciled_away
                     if _names_node(_hw_host(name), host) or _names_node(_hw_host(name), was)
                     and not _of_a_longer_name(_hw_host(name), was)]
            if len(names) == 1:
                self.reconciled_away.discard(names[0])
                backup = os.path.join(self._rules_dir(), "backup")
                paths = sorted(glob.glob(os.path.join(backup, glob.escape(names[0]) + ".*")))[-1:]
        moved, rewritten, superseded = [], [], []
        for path in dict.fromkeys(paths):
            if not os.path.isfile(path):
                continue
            try:
                document = _read_yaml(path)
            except FileNotFoundError:
                continue
            changed = _relabel_document(document, want)
            if path == target and not changed:
                continue
            if path != target and os.path.isfile(target):
                # The node already has a file under the name it answers to now, so this one
                # is what it was called before. Writing it to the target promoted the old
                # name's contents over whatever has been written since - which is what the
                # reconcile was taught not to do, and this path, which the rename hook takes
                # automatically, was still doing.
                _discard(path)
                superseded.append(os.path.basename(path))
                continue
            self._write_rules(target, document)
            if path != target:
                _discard(path)
                moved.append(os.path.basename(path))
            if changed:
                rewritten.append(os.path.basename(target))
        answer = {"node": node, "hostname": host, "moved": moved, "rewritten": rewritten,
                  **({"superseded": superseded} if superseded else {})}
        if moved or rewritten or superseded:
            answer["reloaded"] = self.reload_reported()
            LOGGER.info("hardware rules for %s: moved %s, rewritten %s, superseded %s",
                        node, moved, rewritten, superseded)
        return answer

    def rename_hw_rules(self, node: str, body: dict = None) -> dict:
        """
        The rule files of a node that has been renamed, carried to its new name. The
        previous name has to be given: nothing else can find the files it was written
        under, because Luna no longer holds it.
        """
        was = str((body or {}).get("was") or "").strip()
        if not was:
            raise BadRequest("was names what the node was called before it was renamed")
        return self.repair_hw_rules(node, was=was)

    def remove_hw_rules(self, node: str) -> dict:
        """
        Retire the files that name a node that is gone: out of the glob Prometheus loads.
        """
        retired = [name for name in (self._retire(path) for path in self._hw_paths(node)) if name]
        answer = {"node": node, "retired": retired}
        if retired:
            answer["reloaded"] = self.reload_reported()
        return answer

    def node_updated(self, name: str, newnodename: str = "", group: str = "", **_) -> str:
        """
        Luna accepted a rename or a move between groups: the rule files follow.

        Fields a Luna hook gains later are taken and ignored. Refusing them would raise
        inside the dispatcher, which wakes the renders outside its own guard: the renders
        would wake and the rule files would be left unrepaired, reading as success.
        """
        outcome = self.repair_hw_rules(newnodename or name, was=name if newnodename else "")
        return f"{name}: moved {outcome.get('moved', [])}, rewritten {outcome.get('rewritten', [])}"

    def node_deleted(self, name: str, **_) -> str:
        """
        Luna removed the node: whatever still names it is retired.

        Lenient about what else it is handed, for the reason node_updated is.
        """
        self.reconciled_away -= {gone for gone in self.reconciled_away
                                 if _names_node(_hw_host(gone), name)}
        return f"{name}: retired {self.remove_hw_rules(name)['retired']}"

    def _retire(self, path: str) -> str:
        """
        Move one rule file under backup/ with a timestamp, so nothing is lost and nothing loads.
        """
        backup = os.path.join(self._rules_dir(), "backup")
        os.makedirs(backup, exist_ok=True)
        kept = os.path.join(backup, f"{os.path.basename(path)}.{time.strftime('%Y%m%d-%H%M%S')}")
        try:
            os.replace(path, kept)
        except FileNotFoundError:
            return ""
        _prune_copies(backup, os.path.basename(path))
        LOGGER.info("retired %s to %s", path, kept)
        return os.path.basename(path)

    def _host_of(self, node: str) -> str:
        """
        The hostname Prometheus labels this node with: Luna's, as the targets render uses it.
        """
        return (_luna_node(node)[1] or {}).get("hostname") or node

    def _hw_paths(self, node: str) -> list:
        """
        The rule files that name this node: the names Luna holds for it, or failing Luna,
        what the filenames say.

        A node is unique in Luna, so its name and its hostname address its files directly.
        A filename cannot say that much: a node whose name
        and hostname differ in their short form answers to neither by file, so its rules
        were a 404 while they sat on disk, its retire found nothing and left a node that
        was gone still alerting, and the import it asks for itself after boot regenerated,
        backed up and reloaded on every boot.

        The search by filename is what is left when Luna cannot answer - a node that has
        been deleted, which is exactly when the retire and the delete hook have to find its
        files. There a short name may name two files, because two nodes whose hostnames
        differ only past the first dot share one, and serving, rewriting or retiring either
        of them on the other's behalf is the mistake the reconcile was taught not to make.
        Two is refused loudly and answers nothing, so a caller gets "no rules held for this
        node" rather than another node's, and whoever reads the log sees which two files.
        """
        directory = self._rules_dir()
        answering = True
        try:
            held, record = _luna_node(node)
        except ServiceUnavailable as error:
            # A retire and the delete hook have to find the files with Luna unreachable, and
            # that is the same answer as for a node Luna no longer holds. Said, not swallowed.
            LOGGER.warning("Luna could not say which files are %s's (%s), so they are taken "
                           "from the file names instead", node, error.message)
            record, answering = None, False
        if record is not None:
            # The hostname first: that is the name a file is written under, and the node's
            # own name is what a file written before a rename still carries.
            return [path for path in (os.path.join(directory, HW_RULES.format(host=name))
                                      for name in _file_hosts(held, record))
                    if os.path.isfile(path)]
        pattern = os.path.join(directory, HW_RULES.format(host="*"))
        found = sorted(path for path in glob.glob(pattern)
                       if _names_node(_hw_host(path), node)
                       and not (answering and _of_a_longer_name(_hw_host(path), node)))
        if len(found) > 1:
            LOGGER.error("%s could be any of %s, which share its short name, so none of "
                         "them is taken for it: name the node as its file does", node,
                         [os.path.basename(path) for path in found])
            return []
        return found

    def _generate_hw_rules(self, host: str) -> dict:
        """
        Ask Prometheus which components this host has, and build one rule each, as Luna does.
        """
        components = self._components(host)
        if not components:
            raise BackendFailure(
                f"no data found for {host}; the hardware exporter has not been scraped yet")
        hardware = (self.settings().get("settings") or {}).get("hw") or {}
        grace = self._config().get("hw_alert_grace") or DEFAULT_CONFIG["hw_alert_grace"]
        rules = []
        for component in components:
            labels = COMPONENT_LABELS
            if component.get("class") == "network" and component.get("description") == "interface":
                labels = INFINIBAND_LABELS
            selector = ",".join(f'{key}="{quoted(component[key])}"'
                                for key in labels if component.get(key))
            rules.append({
                "alert": HW_ALERT,
                "expr": f"absent({HW_METRIC}{{{selector}}})",
                "for": grace,
                "labels": {"severity": "warning", "category": "hardware",
                           "nhc": bool(hardware.get("nhc", True)),
                           "disabled": bool(hardware.get("disabled", False))},
                "annotations": {"description": HW_DESCRIPTION},
            })
        # Prometheus answers the components in no particular order, and the other controller
        # compares these files by their bytes.
        rules.sort(key=lambda rule: rule["expr"])
        return {"groups": [{"name": HW_GROUP, "rules": rules}]}

    def _components(self, host: str) -> list:
        """
        The hardware exporter's series for this host, one label set per component.
        """
        query = (f'count({HW_METRIC}{{class=~"{HW_CLASSES}", hostname="{host}", '
                 f'description!~"Virt|virt|USB", product!~"Virt.*"}}) '
                 f'by ({",".join(COMPONENT_LABELS)})')
        answer = self._query(query)
        result = ((answer.json() or {}).get("data") or {}).get("result") or []
        return [dict(item.get("metric") or {}) for item in result]

    # ----------------------------------------------------- what Prometheus reports

    def reported_rules(self, alerts: bool = False) -> dict:
        """
        The rule groups Prometheus holds, as Prometheus reports them.

        A file Prometheus refused is not here at all - it keeps the configuration it had -
        so the files it did load are what tells a reader that one of ours was not taken.
        With ?alerts=true only the rules holding an alert, each with its own: rules can
        share a name and labels, so a reader cannot tell which of them an alert belongs to.
        """
        groups = [_group(one, bool(alerts))
                  for one in self._reported("/rules").get("groups") or []]
        answer = {"files": sorted({one["file"] for one in groups if one["file"]}),
                  # Only err: a rule Prometheus has not reached yet is unknown, which every
                  # rule is for an evaluation interval after a reload.
                  "unhealthy": len([rule for one in groups for rule in one["rules"]
                                    if rule["health"] == "err"]),
                  "groups": groups}
        if alerts:
            # After the count, which is of every rule. Nearly all of an estate's rules hold
            # no alert, and they are what this answer's size is.
            for one in groups:
                one["rules"] = [rule for rule in one["rules"] if rule["alerts"]]
        return answer

    def reported_alerts(self) -> dict:
        """
        What Prometheus has evaluated to an alert, firing or still pending.
        """
        held = self._reported("/alerts").get("alerts") or []
        return {"count": len(held), "alerts": [_alert(one) for one in held]}

    def reported_hostnames(self) -> dict:
        """
        The hosts Prometheus scrapes, by the hostname label of their targets: Luna's nodes
        and controllers, the targets outside Luna and a site's own jobs alike.
        """
        held = {(one.get("metric") or {}).get("hostname")
                for one in self.instant("max by (hostname) (up)")}
        names = sorted(name for name in held if name)
        return {"count": len(names), "hostnames": names}

    def reported_hardware(self, node: str) -> dict:
        """
        The parts lshw reports for one node, each as the labels of its series. The hostname
        is matched whole, so the answer is one node's however many Prometheus scrapes.
        """
        held = self.instant(f'{HW_METRIC}{{hostname="{quoted(node)}", id=~"{HW_PARTS}"}}')
        return {"count": len(held), "components": [one.get("metric") or {} for one in held]}

    def reported_labels(self) -> dict:
        """
        The label names of what Prometheus scraped lately, which a selector is written from.
        """
        return self._listed("/labels", "names")

    def reported_label_values(self, label: str, exporter: str = "") -> dict:
        """
        The values one label has among what Prometheus scraped lately; with an exporter
        named, among its series only.
        """
        # It becomes part of the path asked of Prometheus.
        if not exporters.LABEL_NAME.fullmatch(label):
            raise BadRequest(f"{label!r} is not a label name")
        among = {"match[]": f'{{exporter="{quoted(exporter)}"}}'} if exporter else {}
        return self._listed(f"/label/{label}/values", "values", among)

    def _listed(self, path: str, key: str, among: dict = None) -> dict:
        """
        One of Prometheus' lists of names, cut at LISTED and saying so.
        """
        held = self._reported(path, {**(among or {}), "limit": LISTED + 1,
                                     "start": int(time.time()) - LISTED_SINCE}) or []
        return {"count": min(len(held), LISTED), "truncated": len(held) > LISTED,
                key: held[:LISTED]}

    def _reported(self, path: str, params: dict = None) -> dict:
        """
        What Prometheus answers under one of its own read routes.

        An error document is raised rather than shaped: Prometheus answers one with 200,
        and nothing firing and not being able to ask read the same once it is.
        """
        document = self._call(path, params).json() or {}
        if document.get("status") != "success":
            raise BackendFailure(f"Prometheus answered an error at {API}{path}: "
                                 f"{document.get('error') or document.get('status') or '?'}")
        return document.get("data") or {}

    def instant(self, query: str) -> list:
        """
        The samples one instant query answers, for a plugin reading a series through this one.
        """
        document = self._query(query).json() or {}
        if document.get("status") != "success":
            raise BackendFailure(f"Prometheus answered an error for a query: "
                                 f"{document.get('error') or document.get('status') or '?'}")
        return (document.get("data") or {}).get("result") or []

    def query(self, body: dict = None) -> dict:
        """
        What Prometheus answers an expression of the caller's over the last minutes, which
        is how a rule is tried before it is saved. Nothing is written.
        """
        promql = str((body or {}).get("promql") or "")
        if not promql.strip():
            raise BadRequest("promql is needed: the expression to ask Prometheus")
        end = int(time.time())
        document = self._bounded("/query_range", {
            "query": promql, "start": end - QUERY_SPAN, "end": end,
            "step": QUERY_STEP, "timeout": f"{QUERY_SECONDS}s"})
        if document.get("status") != "success":
            reason = document.get("error") or document.get("status") or "?"
            if document.get("errorType") in QUERY_MISTAKES:
                raise BadRequest(f"Prometheus does not take this expression: {reason}")
            raise BackendFailure(f"Prometheus answered an error for a query: {reason}")
        held = (document.get("data") or {}).get("result") or []
        return {"count": len(held),
                "series": [{"labels": one.get("metric") or {}, "points": one.get("values") or []}
                           for one in held[:QUERY_SERIES]]}

    # ------------------------------------------------------- reaching Prometheus

    def _query(self, query: str):
        """
        One instant query, which is how this plugin reads a series.
        """
        return self._call("/query", {"query": query})

    def _call(self, path: str, params: dict = None, unread: bool = False):
        """
        One request to Prometheus. Its certificate is verified against the system trust
        store, which is where the cluster CA is installed; the first call is also the probe
        that finds a loopback address the certificate does not carry, so the rules go on
        being written there.

        `unread` hands the answer back whatever its status and with its body still to
        read, for a caller that bounds what it takes and passes on Prometheus' reason.
        """
        configured = self._config().get("prometheus_url", DEFAULT_CONFIG["prometheus_url"])
        url = self.prometheus_url or configured
        upgraded = False
        for _ in (1, 2, 3):
            verify = not (tls.is_loopback(url) and self.unverified_from
                          and time.monotonic() - self.unverified_from <= UNVERIFIED_FOR)
            try:
                # The store is asked for inside the try, so a system without one is a
                # verification that cannot succeed and is answered where a failed one is -
                # never by asking anyway.
                answer = requests.get(f"{url}{API}{path}", params=params,
                                      timeout=20, stream=unread,
                                      verify=tls.system_trust() if verify else False)
            except requests.exceptions.SSLError as error:
                # The controller's certificate carries the box's own names, never localhost,
                # so the loopback is the one address a healthy cluster cannot verify. Any
                # other address is somebody else's, and a refusal there stays a refusal.
                if verify and tls.is_loopback(url):
                    self.unverified_from = time.monotonic()
                    LOGGER.warning("Prometheus at %s did not verify (%s); asking the "
                                   "loopback unverified, and verifying again in %ss",
                                   url, error, UNVERIFIED_FOR)
                    continue
                raise BackendFailure(f"Prometheus is not answering: {error}") from None
            except requests.RequestException as error:
                raise BackendFailure(f"Prometheus is not answering: {error}") from None
            if answer.status_code == 400 and "HTTPS server" in answer.text and not upgraded:
                url = tls.other_scheme(url)
                upgraded = True
                continue
            break
        if answer.status_code >= 400 and not unread:
            raise BackendFailure(f"Prometheus answered {answer.status_code} at {url}")
        if url != (self.prometheus_url or configured):
            LOGGER.warning("Prometheus answers on %s, not %s; using that from now on",
                           url, configured)
            self.prometheus_url = url
        return answer

    def _bounded(self, path: str, params: dict) -> dict:
        """
        What Prometheus answers an expression of the caller's with, a refusal included,
        read to QUERY_BYTES and no further: the answer is held in memory.
        """
        answer = self._call(path, params, unread=True)
        taken = b""
        try:
            for chunk in answer.iter_content(65536):
                taken += chunk
                if len(taken) > QUERY_BYTES:
                    raise BadRequest(
                        f"the expression answers more than {QUERY_BYTES >> 20} MiB, which "
                        f"is more than is read of one answer; narrow it, to one group for "
                        f"instance")
            document = json.loads(taken)
        except requests.RequestException as error:
            raise BackendFailure(f"Prometheus is not answering: {error}") from None
        except ValueError:
            document = None
        finally:
            answer.close()
        if not isinstance(document, dict):
            return {"error": f"it answered {answer.status_code} and no document"}
        return document

    # --------------------------------------------------------------- exporters

    def list_exporters(self, caller=None) -> dict:
        """
        What is scraped and where: the baseline, what this site has defined on top of it, and
        every scope that deviates.

        The baseline's digest is here because that file is NOT replicated - only the deviations
        are - so two controllers can disagree about it while the database looks converged. One
        call per controller and the two digests settle it.
        """
        baseline, definitions, scopes, read = self._exporter_inputs(say=True)
        path = self._config().get("exporters_file") or DEFAULT_CONFIG["exporters_file"]
        return {"factory": {"path": path, "digest": exporters.digest(path),
                            "read": read,
                            "reason": "" if read else
                                      "no nodes section was read from this file - it is "
                                      "absent, unreadable, or names none; the exporters built "
                                      "into the daemon are in use",
                            "ignored": list(exporters.IGNORED),
                            "nodes": baseline.get(exporters.NODES) or {},
                            "controllers": baseline.get(exporters.CONTROLLERS) or {},
                            "hosts": sorted(baseline.get(exporters.HOSTS) or {})},
                "defined": definitions, "applied": scopes}

    def _state(self, kind: str, name: str, changes: dict) -> dict:
        """
        Change one exporter document and wake the render that reads it.

        Only the keys sent are written, and `amend` is what makes the read and the write one
        step: taken separately, two callers changing different exporters of one scope each
        kept their own and dropped the other's.

        Removal is `forget`, which marks the row rather than deleting it: the peer re-adds a
        row that is missing here, so a real delete comes back within the sweep interval.
        """
        # The name becomes a declaration's name, which the column holds to 255 characters: a
        # longer one is a caller's mistake and belongs in a refusal rather than a database error.
        if not name or len(name) > 255:
            raise BadRequest("a name is needed, of at most 255 characters")
        stored = declarations.amend(PLUGIN, kind, name, changes or {}, {})
        # Qualified with the plugin, because a render's bare manifest input is compared that
        # way: a bare kind here wakes nothing, and the change then waits for a node to move.
        renders().notify(f"{PLUGIN}.{kind}")
        return stored

    def set_exporter(self, exporter: str, body: dict = None) -> dict:
        """
        Define an exporter the baseline does not have, or change one that it does.
        """
        if exporter in RESERVED:
            # /exporters/applied with the scope left off lands here, and would otherwise
            # define an exporter named after the path word and scrape it on every node.
            raise BadRequest(f"{exporter} is part of the path, not an exporter name")
        sent = {k: v for k, v in (body or {}).items() if v is not None}
        # Checked here as the file's reader checks it, so a shape the render cannot use is a
        # refusal with a reason rather than a row that breaks service discovery later.
        if exporters.checked(exporter, sent, "the request", strict=True) is None:
            raise BadRequest("an exporter is a mapping of fields")
        # Only what was actually sent: the binder fills every unset optional with None, and
        # writing those would blank the port this exporter is scraped on.
        return {"exporter": exporter,
                "fields": self._state(exporters.DEFINITION, exporter, exporters.as_text(sent))}

    def _forget(self, kind: str, name: str) -> bool:
        """
        Mark one document deleted and wake the render that read it.
        """
        # The same bound the write path applies: a name this long is a caller's mistake either
        # way, and answering 200 to it only because this is the delete would hide that.
        if not name or len(name) > 255:
            raise BadRequest("a name is needed, of at most 255 characters")
        gone = declarations.forget(PLUGIN, kind, name)
        if gone:
            renders().notify(f"{PLUGIN}.{kind}")
        return gone

    def remove_exporter(self, exporter: str) -> dict:
        """
        Forget what this site said about an exporter, leaving the baseline to speak.
        """
        if exporter in RESERVED:
            # DELETE /exporters/applied with the scope left off lands here, and would answer
            # 200 while the scope's deviations stay exactly where they were.
            raise BadRequest(f"{exporter} is part of the path, not an exporter name")
        return {"exporter": exporter, "forgotten": self._forget(exporters.DEFINITION, exporter),
                "fields": {}}

    def set_applied(self, where: str, body: dict = None) -> dict:
        """
        Where an exporter applies, and what it looks like there: a mapping of exporter name to
        false to switch it off, true to take the baseline, or fields to change.
        """
        sent = (body or {}).get("exporters")
        if not isinstance(sent, dict):
            raise BadRequest("exporters must be a mapping of exporter name to false, true, "
                             "or the fields to change")
        kept = {}
        for name, deviation in sent.items():
            kept[name] = deviation
            if isinstance(deviation, dict):
                exporters.checked(name, deviation, "the request", strict=True)
                kept[name] = exporters.as_text(deviation)
            elif deviation is not None and not isinstance(deviation, bool):
                # Stored, it reads as on and is warned about per node on every render.
                raise BadRequest(f"the deviation for {name} is {deviation!r}, which is not "
                                 f"false, true or the fields to change")
        return {"applied": where, "exporters": self._state(exporters.SCOPE, where, kept)}

    def remove_applied(self, where: str) -> dict:
        """
        Drop every deviation held for one scope.
        """
        return {"applied": where, "forgotten": self._forget(exporters.SCOPE, where),
                "exporters": {}}

    def show_applied(self, where: str) -> dict:
        """
        What Prometheus will scrape there once everything has been resolved, so an operator can
        look before the render does it for real.

        A name that is no scope at all answers exists: false and nothing scraped. Read as the
        cluster, a misspelled scope answered for every node instead - byte for byte what the
        cluster would have answered, including another operator's deviations, and previewing
        as though the scope the caller named had been applied.
        """
        baseline, definitions, scopes = self._exporter_inputs()
        if where in (exporters.EVERY_CONTROLLER,) or where in (baseline.get(exporters.HOSTS) or {}):
            resolved = exporters.for_controller(where, baseline, definitions, scopes)
        elif where.startswith("node:"):
            name = where.split(":", 1)[1]
            record = luna().node(name) or {}
            resolved = exporters.for_node(name, record.get("group") or "",
                                          baseline, definitions, scopes)
        elif where.startswith("group:"):
            resolved = exporters.for_node("", where.split(":", 1)[1],
                                          baseline, definitions, scopes)
        elif where == exporters.CLUSTER:
            resolved = exporters.for_node("", "", baseline, definitions, scopes)
        elif where in scopes:
            # A controller whose hostname this controller's own exporters file does not name.
            # That file is not replicated, so a row written for the peer can be held here
            # while the file knows nothing of it; resolved as a node, it would answer from
            # the wrong section of the baseline.
            resolved = exporters.for_controller(where, baseline, definitions, scopes)
        else:
            # Said in the answer rather than as a 404: this route publishes none, and exists
            # is how the hardware rules listing already says a name is not held.
            return {"applied": where, "exists": False, "exporters": {}}
        return {"applied": where, "exporters": resolved}

    def _exporter_inputs(self, say: bool = False) -> tuple:
        """
        The baseline, whatever the site has defined on top of it, and where each one applies.

        No file means an installation that predates it, so the five this daemon shipped with are
        the baseline and the render is what it was yesterday.
        """
        path = self._config().get("exporters_file") or DEFAULT_CONFIG["exporters_file"]
        baseline = exporters.factory(path)
        read = exporters.NODES in baseline
        if not read:
            baseline = dict(baseline)
            baseline[exporters.NODES] = {name: {"port": port} for name, port in EXPORTERS.items()}
        definitions = {row["name"]: row["body"]
                       for row in declarations.listing(PLUGIN, exporters.DEFINITION)}
        scopes = {row["name"]: row["body"]
                  for row in declarations.listing(PLUGIN, exporters.SCOPE)}
        return (baseline, definitions, scopes, read) if say else (baseline, definitions, scopes)

    def _target(self, address: str, exporter: str, fields: dict, labels: dict) -> dict:
        """
        One service discovery entry. The labels are the compatibility surface: dashboards and
        alert rules group by them, so a change here is a change to what a customer sees.

        A scrape interval reaches Prometheus only as __scrape_interval__ on the target; set as
        a plain field it would be stored, echoed back and silently ignored.
        """
        held = fields.get("labels")
        carried = dict(held) if isinstance(held, dict) else {}
        for field, label in (("interval", "__scrape_interval__"),
                             ("timeout", "__scrape_timeout__")):
            if fields.get(field):
                carried[label] = str(fields[field])
        # Last, so a site cannot rename the labels dashboards and alert rules group by.
        carried.update(labels)
        return {"targets": [f"{_bracket_if_v6(address)}:{fields['port']}"], "labels": carried}

    # --------------------------------------------------------------- renders

    def render_targets(self) -> list:
        """
        The service discovery document, built once per change, not per poll.
        """
        baseline, definitions, scopes = self._exporter_inputs()
        nodes = luna().nodes()
        if not nodes:
            # As the other renders do: an empty answer is not a cluster with no nodes, and a
            # document without them empties service discovery for every node at once. Failing
            # here keeps the last document being served.
            raise ServiceUnavailable("no nodes yet, so the targets already served are kept")
        targets = []
        for name, node in nodes.items():
            address = _provision_address(node) or node.get("hostname") or name
            labels = {"hostname": node.get("hostname") or name}
            if node.get("group"):
                labels["luna_group"] = node["group"]
            for exporter, fields in exporters.for_node(name, node.get("group") or "",
                                                       baseline, definitions, scopes).items():
                targets.append(self._target(address, exporter, fields,
                                            {"exporter": exporter, **labels}))
        hosts = baseline.get(exporters.HOSTS) or {}
        for host, where in hosts.items():
            address = (where or {}).get("address") or host
            for exporter, fields in exporters.for_controller(host, baseline,
                                                             definitions, scopes).items():
                targets.append(self._target(address, exporter, fields,
                                            {"exporter": exporter, "luna_group": "controller",
                                             "hostname": host}))
        LOGGER.info("rendered %d target(s) for %d node(s) and %d controller(s)",
                    len(targets), len(nodes), len(hosts))
        return targets

    def render_rule_files(self) -> dict:
        """
        Write the generic and service documents, then make the hardware files agree with Luna.
        """
        stored = declarations.read(PLUGIN, "rules", "", None)
        written = self._write_rule_documents(stored) if stored is not None else []
        reconciled = self._reconcile_hw_rules(luna().nodes())
        answer = {"written": written, **reconciled}
        if written or any(reconciled[kind] for kind in ("repaired", "retired", "superseded")):
            answer["reloaded"] = self.reload_reported()
        return answer

    def render_other_targets(self) -> dict:
        """
        Put the targets that are not Luna's on disk, where Prometheus' file_sd reads them.

        This is what writes the file on the controller the document was not sent to: the
        declaration replicates, and a declaration arriving from the peer wakes the renders
        that read it.
        """
        stored = declarations.read(PLUGIN, "targets", OTHER_TARGETS, None)
        if stored is None:
            return {"targets": 0, "written": ""}
        return {"targets": len(stored.get("targets") or []),
                "written": self._write_other_targets(stored)}

    def _write_other_targets(self, stored: dict) -> str:
        """
        The file_sd document on disk.

        No reload is asked for: Prometheus watches the files its file_sd reads and takes a
        change by itself, which it does not do for a rule file.
        """
        directory = self._config().get("other_targets_directory",
                                       DEFAULT_CONFIG["other_targets_directory"])
        groups = (stored or {}).get("targets") or []
        written = files.write_yaml(os.path.join(directory, OTHER_TARGETS_FILE), groups)
        LOGGER.info("wrote %d target group(s) outside Luna to %s", len(groups), written)
        return written

    def _reconcile_hw_rules(self, nodes: dict) -> dict:
        """
        Every hardware file names a node Luna has, under its current host and group, or it
        is retired. An empty node list is left alone, so nothing goes on Luna saying nothing.
        """
        repaired, retired, superseded = [], [], []
        if not nodes:
            return {"repaired": repaired, "retired": retired, "superseded": superseded}
        by_host, ambiguous = _by_host(nodes)
        # Read once: the setting lives in the database, and this loop runs per node.
        directory = self._rules_dir()
        for path in sorted(glob.glob(os.path.join(directory, HW_RULES.format(host="*")))):
            host = _hw_host(path)
            name = by_host.get(host) or by_host.get(host.split(".")[0])
            if name is None and {host, host.split(".")[0]} & ambiguous:
                # Whose file this is cannot be told from its name, and relabelling it to
                # either node would move one node's rules onto another. Left exactly as it
                # is: a wrong answer here is worse than an old file.
                LOGGER.error("%s names %s, which more than one node answers to, so it is "
                             "left alone rather than relabelled to one of them",
                             os.path.basename(path), host)
                continue
            if name is None:
                gone = self._retire(path)
                if gone:
                    retired.append(gone)
                    self.reconciled_away.add(gone)
                continue
            record = nodes[name]
            want = {"hostname": record.get("hostname") or name,
                    "luna_group": record.get("group") or ""}
            target = os.path.join(directory, HW_RULES.format(host=want["hostname"]))
            if path == target and self.seen.get(path) == _stamp(path, want):
                continue
            if path != target and os.path.isfile(target):
                # The node already has a file under the host name it answers to now, so this
                # one is what it was called before. Reading it and writing it to the target
                # promoted the name it had over whatever has been written since the rename,
                # and the stamp that write set then made the loop skip the real file.
                _discard(path)
                self.seen.pop(path, None)
                superseded.append(os.path.basename(path))
                continue
            try:
                document = _read_yaml(path)
            except FileNotFoundError:
                continue
            changed = _relabel_document(document, want)
            if not changed and path == target:
                self.seen[path] = _stamp(path, want)
                continue
            self._write_rules(target, document)
            self.seen[target] = _stamp(target, want)
            if path != target:
                _discard(path)
                self.seen.pop(path, None)
            repaired.append(os.path.basename(target))
        if repaired or retired or superseded:
            LOGGER.info("hardware rules reconciled: repaired %s, retired %s, superseded %s",
                        *(trixlog.named(names) or "none"
                          for names in (repaired, retired, superseded)))
        return {"repaired": repaired, "retired": retired, "superseded": superseded}

    def _write_rule_documents(self, stored: dict) -> list:
        """
        Generic rules and service rules go to the two files Luna used.
        """
        directory = self._rules_dir()
        written = []
        groups = (stored or {}).get("groups") or []
        generic = [item for item in groups if not str(item.get("name", "")).startswith("service")]
        service = [item for item in groups if str(item.get("name", "")).startswith("service")]
        for filename, subset in ((GENERIC_RULES, generic), (SERVICE_RULES, service)):
            path = os.path.join(directory, filename)
            # An emptied subset is written empty, so a group taken out stops firing; a
            # file that already says the same is left alone, so nothing reloads for it.
            try:
                if _read_yaml(path) == {"groups": subset}:
                    continue
            except (OSError, yaml.YAMLError):
                pass
            self._write_rules(path, {"groups": subset})
            written.append(path)
        return written

    def _write_settings(self, stored: dict) -> str:
        """
        Put the settings document on disk for Prometheus to read.
        """
        path = os.path.join(os.path.dirname(self._rules_dir().rstrip("/")), SETTINGS_FILE)
        files.write_yaml(path, (stored or {}).get("settings") or {})
        return path

    def _read_settings_file(self) -> dict:
        """
        What is on disk now, so a render can tell whether it changed.
        """
        path = os.path.join(os.path.dirname(self._rules_dir().rstrip("/")), SETTINGS_FILE)
        if not os.path.isfile(path):
            return {}
        with open(path, "r", encoding="utf-8") as handle:
            return yaml.safe_load(handle) or {}

    def _reload_now(self) -> tuple:
        """
        Tell Prometheus to re-read what we wrote, once.

        Prometheus's own checker runs first, in one call, over the files written since the
        last reload rather than over the whole directory. Measured on a thousand-node set:
        one call over every file is 3.2 s and 69 MB, which is not a thing to put on a
        caller's path, and it is not needed - Prometheus re-reads them all itself, and only
        what we just changed can have become bad. In steady state that is a file or two.

        Here rather than per write because a fork is ~35 ms before promtool reads anything,
        so one per node is a cost multiplied by the number of nodes; reloads are already
        shared between callers, so a boot storm pays for a handful of these.

        Refused, nothing is sent: Prometheus would read the files itself, refuse them, abort
        and go on serving its previous configuration - the same outcome, with nobody told.
        """
        with self.pending_lock:
            changed, self.pending_check = sorted(self.pending_check), set()
        on_disk = [path for path in changed if os.path.isfile(path)]
        refused = _promtool_refuses(on_disk)
        if refused:
            # Still on disk and still refused, so the record of them outlives the refusal.
            # Drained here, the next reload for any other node checked only its own file and
            # succeeded, Prometheus went on refusing the directory, and nothing named the bad
            # file again - while the write that caused it reported success on its next try.
            with self.pending_lock:
                self.pending_check.update(on_disk)
            LOGGER.error("not reloading: promtool refuses what is on disk: %s", refused)
            return False, f"promtool refuses the rules on disk: {refused}"
        command = self._config().get("reload_command", DEFAULT_CONFIG["reload_command"])
        result = shell.run(command.split(), timeout=30)
        if not result.ok:
            # Prometheus is on the configuration it had before these were written, so they
            # are owed a reload exactly as a refusal is: drained here, the write that
            # caused this is answered that its rules are in place on its next try.
            with self.pending_lock:
                self.pending_check.update(on_disk)
            LOGGER.error("reload failed: %s", result.err or result.out)
        return result.ok, result.err or result.out

    def reload_reported(self) -> dict:
        """
        Reload, and say in the answer whether Prometheus took it.

        These paths have no caller waiting on the reload, and the files are written either
        way - a refusal must not turn a completed write into a failure. But dropping the
        outcome left the one case that matters invisible: Prometheus refused the files, kept
        its previous configuration, and the answer said the rules were in place.
        """
        ok, message = RELOADS.run(self._reload_now)
        if ok:
            return {"ok": True}
        return {"ok": False, "message": str(message)[:500]}

    def reload_or_fail(self, what: str) -> None:
        """
        Reload, and say so in the answer when Prometheus did not take it.
        """
        ok, message = RELOADS.run(self._reload_now)
        if not ok:
            raise BackendFailure(f"{what}, but Prometheus did not reload: {message}")


class SharedReload:
    """
    One reload serves every caller waiting for it. A caller takes a ticket after its write;
    a reload covers every ticket taken before it started, so nobody is answered by a
    reload that ran before their file was on disk.
    """

    def __init__(self) -> None:
        """
        No ticket taken, no reload run.
        """
        self.condition = threading.Condition()
        self.issued = 0
        self.covered = 0
        self.running = False
        self.outcome: tuple = (True, "")
        self.runs = 0

    def run(self, reload) -> tuple:
        """
        Wait for, or run, a reload that covers this caller, and answer its outcome.
        """
        with self.condition:
            self.issued += 1
            ticket = self.issued
            while self.covered < ticket:
                if self.running:
                    self.condition.wait()
                    continue
                self.running = True
                covers = self.issued
                self.condition.release()
                try:
                    outcome = reload()
                except Exception as error:
                    outcome = (False, str(error))
                finally:
                    self.condition.acquire()
                self.running = False
                self.covered = covers
                self.outcome = outcome
                self.runs += 1
                self.condition.notify_all()
            return self.outcome


RELOADS: SharedReload = SharedReload()


def _hw_host(path: str) -> str:
    """
    The host a hardware rule file names, read from its filename alone.
    """
    name = os.path.basename(path)
    prefix, suffix = HW_RULES.split("{host}")
    if name.startswith(prefix) and name.endswith(suffix):
        return name[len(prefix):-len(suffix)]
    return ""


def _luna_node(node: str) -> tuple:
    """
    The node Luna holds for this name, as the name it has there and its record, or None.

    By the whole name first: a node's name may hold dots, and node001.b taken for node001
    hands one node's rules to another. The name before the first dot counts only where
    the name asked is that node's hostname.
    """
    record = luna().node(node)
    short = node.split(".")[0]
    if record is not None or short == node:
        return node, record
    record = luna().node(short) or {}
    return (short, record) if record.get("hostname") == node else (node, None)


def _file_hosts(node: str, record: dict) -> list:
    """
    The hosts a node's rule files may be named for, as Luna holds the node: its hostname,
    and its own name there, whole.
    """
    return list(dict.fromkeys([record.get("hostname") or node, node]))


def _by_host(nodes: dict) -> tuple:
    """
    Which node a file's host name belongs to, and the names that cannot say.

    Two nodes whose names differ only past the first dot share a short name, and taking
    the first of them relabelled one node's file to the other and discarded the loser's -
    two genuinely different nodes merged onto one file. A name more than one node answers
    to is dropped rather than left pointing at whichever node was seen first: a lookup
    then finds nothing, which is the honest answer, instead of a guess that reads like a
    fact.
    """
    by_host, ambiguous = {}, set()
    for name, record in nodes.items():
        for key in (name.split(".")[0], record.get("hostname") or name):
            if by_host.get(key, name) != name:
                ambiguous.add(key)
            by_host.setdefault(key, name)
    for key in ambiguous:
        by_host.pop(key, None)
    return by_host, ambiguous


def _names_node(host: str, node: str) -> bool:
    """
    Whether a file's host is this node: its name as it stands or with a domain after it,
    never by prefix and never by the part before a dot in the name.
    """
    return host == node or host.startswith(node + ".")


def _of_a_longer_name(host: str, node: str) -> bool:
    """
    Whether a file that starts with this node's name is that of a node Luna holds under
    a longer one: node001.b.cluster is node001.b's. Asked per name the host could spell,
    so a node's own file costs a call for each label of its domain.
    """
    labels = host[len(node):].split(".")[1:]
    names = (".".join([node] + labels[:count + 1]) for count in range(len(labels)))
    held = ((name, luna().node(name)) for name in names)
    return any(record is not None and host in _file_hosts(name, record) for name, record in held)


def _relabel(expr: str, values: dict) -> str:
    """
    Rewrite the equality matchers on the node labels inside an expression, and nothing else.
    """
    def one(match):
        """
        One matcher: replaced when it names a node label with =, kept to the character otherwise.
        """
        key, operator = match.group(1), match.group(2)
        if operator == "=" and key in NODE_LABELS and values.get(key):
            return f'{key}="{quoted(values[key])}"'
        return match.group(0)
    return MATCHER.sub(one, expr)


def _relabel_document(document: dict, values: dict) -> bool:
    """
    Apply the relabel to every rule in a document; True when anything changed.
    """
    changed = False
    for group in document.get("groups") or []:
        for rule in group.get("rules") or []:
            expr = str(rule.get("expr") or "")
            fixed = _relabel(expr, values)
            if fixed != expr:
                rule["expr"] = fixed
                changed = True
            # Every node label, not the hostname alone: the pass that fixes the expression
            # is the only one that will look, so a label left behind is left for good.
            labels = rule.get("labels") or {}
            for key in NODE_LABELS:
                want = values.get(key)
                if labels.get(key) and want and labels[key] != want:
                    labels[key] = want
                    changed = True
    return changed


def _discard(path: str) -> None:
    """
    Remove a file another repair may already have moved; absence is the outcome wanted.
    """
    try:
        os.remove(path)
    except FileNotFoundError:
        pass


def _prune_copies(backup: str, basename: str) -> list:
    """
    Discard all but the newest KEEP_COPIES copies of one rule file, and say what went.

    Keyed on the whole file name and the dot that follows it, so one node's copies are never
    counted as another's where a name is a prefix of a longer one. Ordered by the stamp in the
    name rather than by mtime: a copy carries the mtime of the file it was taken from, which
    says when the rules last changed and not when the copy was made.
    """
    kept = sorted(name for name in os.listdir(backup) if name.startswith(f"{basename}."))
    older = kept[:-KEEP_COPIES]
    for name in older:
        _discard(os.path.join(backup, name))
    return older


def _read_yaml(path: str) -> dict:
    """
    One rule file as a document, empty when the file is.
    """
    with open(path, "r", encoding="utf-8") as handle:
        return yaml.load(handle, Loader=SAFE_LOADER) or {"groups": []}


def _stamp(path: str, want: dict) -> tuple:
    """
    What a file looked like and which host and group it named, or None if it is gone.
    """
    try:
        found = os.stat(path)
    except OSError:
        return None
    return (found.st_mtime_ns, found.st_size, want["hostname"], want["luna_group"])


def _bracket_if_v6(address: str) -> str:
    """
    An address as it goes in front of a port. A v6 address carries colons of its own, so
    without brackets nothing can tell where it ends and the port begins. A hostname is
    neither and goes through as it is.
    """
    try:
        parsed = ipaddress.ip_address(address)
    except ValueError:
        return address
    return f"[{address}]" if parsed.version == 6 else address


def _provision_address(node: dict) -> str:
    """
    The address on the interface the node provisions over, and it has to parse as one.

    Luna substitutes a placeholder rather than omitting the field when an interface holds no
    address. A placeholder is truthy, so it was published as a target - carrying the node's
    own hostname and group labels, addressed to a host no resolver answers. Answering nothing
    is what engages the hostname the caller falls back to, as an absent address already does.

    Parsed rather than compared against that placeholder's text, which would go stale here
    with nothing to say so and would pass whatever Luna substituted next.
    """
    wanted = node.get("provision_interface")
    for interface in node.get("interfaces") or []:
        if interface.get("interface") == wanted:
            held = interface.get("ipaddress") or ""
            # Either family parses. Luna keeps v6 in a column this function does not read, so
            # none arrives here; _target brackets one that does, for the controllers the
            # exporter file names with an address of their own.
            try:
                ipaddress.ip_address(held)
            except ValueError:
                return ""
            return held
    return ""


def _group(held: dict, alerts: bool = False) -> dict:
    """
    One rule group as this daemon describes it, carrying the file Prometheus loaded it from.
    """
    return {"name": held.get("name", ""),
            "file": held.get("file", ""),
            "last_evaluation": held.get("lastEvaluation", ""),
            "evaluation_time": held.get("evaluationTime", 0),
            "rules": [_rule(one, alerts) for one in held.get("rules") or []]}


def _rule(held: dict, alerts: bool = False) -> dict:
    """
    One rule, with the health and the error of its last evaluation.

    Its alert instances are left out unless they are asked for: a group per node carrying
    every instance is the same document twice, and the alerts route answers them in full.
    """
    rule = {"name": held.get("name", ""),
            "type": held.get("type", ""),
            "state": held.get("state", ""),
            "health": held.get("health", ""),
            "last_error": held.get("lastError", ""),
            "last_evaluation": held.get("lastEvaluation", ""),
            "evaluation_time": held.get("evaluationTime", 0),
            "duration": held.get("duration", 0),
            "keep_firing_for": held.get("keepFiringFor", 0),
            "query": held.get("query", ""),
            "labels": held.get("labels") or {},
            "annotations": held.get("annotations") or {}}
    if alerts:
        rule["alerts"] = [_alert(one) for one in held.get("alerts") or []]
    return rule


def _alert(held: dict) -> dict:
    """
    One alert in the words the alertmanager plugin answers one in, so a reader can hold the
    two views of it side by side.

    Nothing says what is quietening it. That is Alertmanager's to know, and an empty
    `silenced_by` here would read as nothing being silenced.
    """
    labels = held.get("labels") or {}
    return {"name": labels.get("alertname", ""),
            "state": held.get("state", ""),
            "labels": labels,
            "annotations": held.get("annotations") or {},
            "starts_at": held.get("activeAt", ""),
            "value": held.get("value", "")}
