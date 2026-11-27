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
A rule written from ^ to $ is applied to the whole value.

Python's $ also matches before one trailing newline, so `.match` with such a rule takes
"name\n" for "name". `.fullmatch` does not, and is what every one of these checks uses.
"""

__author__      = "Antoine Schonewille"
__copyright__   = "Copyright 2026, TrinityX [TRIX Daemon]"
__license__     = "GPL"
__version__     = "1.0"
__maintainer__  = "Antoine Schonewille"
__email__       = "antoine.schonewille@clustervision.com"
__status__      = "Production"

import ast
import os

import pytest

import trixd
from trixd.common.constants import API_PREFIX
from trixd.common.errors import BadRequest

from tests.unit.test_plugins import _prometheus_rig


def _modules() -> dict:
    """
    Every module that ships, parsed, by its path under trixd/.
    """
    root = os.path.dirname(trixd.__file__)
    parsed = {}
    for directory, _, names in os.walk(root):
        for name in names:
            if name.endswith(".py"):
                path = os.path.join(directory, name)
                with open(path, encoding="utf-8") as handle:
                    parsed[os.path.relpath(path, root)] = ast.parse(handle.read())
    return parsed


def _assigned(tree: ast.AST):
    """
    Each name a module binds, with the expression bound to it.
    """
    for node in ast.walk(tree):
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets = [node.target]
        else:
            continue
        for target in targets:
            if isinstance(target, ast.Name):
                yield target.id, node.value


def _text(node: ast.AST, strings: dict) -> set:
    """
    The pattern an expression stands for: a literal, or a name some module binds to one.
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return {node.value}
    if isinstance(node, ast.Name):
        return strings.get(node.id, set())
    return set()


def _is_call(node: ast.AST, method: str) -> bool:
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
            and node.func.attr == method)


def _anchored(modules: dict) -> tuple:
    """
    The patterns that end in $: the names bound to such a string anywhere, and per module
    the names bound to such a pattern compiled.
    """
    strings = {}
    for tree in modules.values():
        for name, value in _assigned(tree):
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                strings.setdefault(name, set()).add(value.value)
    ending = {name for name, texts in strings.items()
              if any(text.endswith("$") for text in texts)}
    compiled = {}
    for path, tree in modules.items():
        for name, value in _assigned(tree):
            if (_is_call(value, "compile") and value.args
                    and any(text.endswith("$") for text in _text(value.args[0], strings))):
                compiled.setdefault(path, set()).add(name)
    return ending, compiled


def _calls(modules: dict, method: str) -> list:
    """
    Every call of this method on a pattern that ends in $, as path:line and the pattern's name.
    """
    ending, compiled = _anchored(modules)
    anywhere = set().union(*compiled.values()) if compiled else set()
    found = []
    for path, tree in sorted(modules.items()):
        for node in ast.walk(tree):
            if not _is_call(node, method):
                continue
            on = node.func.value
            if isinstance(on, ast.Name) and on.id == "re":
                # re.match(PATTERN, value): the pattern is a name bound to the string.
                first = node.args[0] if node.args else None
                name = first.id if isinstance(first, ast.Name) and first.id in ending else None
            elif isinstance(on, ast.Name):
                # A module's own pattern, else one it imported by name.
                own = {bound for bound, _ in _assigned(tree)}
                rules = compiled.get(path, set()) if on.id in own else anywhere
                name = on.id if on.id in rules else None
            else:
                name = on.attr if isinstance(on, ast.Attribute) and on.attr in anywhere else None
            if name:
                found.append(f"{path}:{node.lineno} {name}")
    return found


def test_no_rule_ending_in_dollar_is_applied_with_match():
    """
    Derived from the code, so the next rule written from ^ to $ is held to it as well.
    """
    modules = _modules()
    ending, compiled = _anchored(modules)
    # The walk has to have read the rules, or finding no `.match` on them says nothing.
    assert "UNIT_NAME" in compiled.get(os.path.join("plugins", "services", "backend.py"), set())
    assert "NAME_RULE" in compiled.get(os.path.join("core", "plugins", "scaffold.py"), set())
    assert "PLUGIN_NAME_PATTERN" in ending
    partial = _calls(modules, "match")
    assert not partial, ("a rule ending in $ takes a value with a newline after it when "
                         "applied with match, use fullmatch: " + ", ".join(partial))
    # And to have seen them applied, by both spellings: a compiled rule and re.fullmatch.
    whole = _calls(modules, "fullmatch")
    assert any(site.endswith(" UNIT_NAME") for site in whole), whole
    assert any(site.endswith(" PLUGIN_NAME_PATTERN") for site in whole), whole


@pytest.mark.parametrize("services", [{"slurmctld": "slurmctld\n"}, {"slurmctld\n": "slurmctld"}])
def test_the_services_catalogue_refuses_a_unit_with_a_newline_after_it(rig, client, headers,
                                                                       services):
    """
    A unit name reaches systemctl as an argument, so it is the rule's whole or it is refused.
    """
    answer = client.patch(f"{API_PREFIX}/services/catalogue", json={"services": services},
                          headers=headers)
    assert answer.status_code == 400, answer.text
    assert "is not a systemd unit name" in answer.text
    fine = client.patch(f"{API_PREFIX}/services/catalogue",
                        json={"services": {"slurmctld": "slurmctld"}}, headers=headers)
    assert fine.status_code == 200, fine.text


def test_an_image_name_with_a_newline_after_it_is_refused():
    """
    A job directory is made from the name, so the name is the rule's whole or it is refused.
    """
    from trixd.plugins.osimage import rules

    rules.check_name("img")
    with pytest.raises(BadRequest, match="name must match"):
        rules.check_name("img\n")


def test_a_hardware_rules_batch_refuses_a_node_with_a_newline_after_it(rig, tmp_path,
                                                                       monkeypatch):
    """
    Refused as not naming a node, before anything is written, rather than answered per node.
    """
    backend = _prometheus_rig(tmp_path, monkeypatch, {})
    with pytest.raises(BadRequest, match="does not name a node"):
        backend.set_hw_rules({"nodes": [{"node": "node001\n"}]})
