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
alertmanager.yml as a document: read as Alertmanager reads it, shown without its secrets,
and changed by a document that sends those secrets back unseen.
"""

__author__      = "Antoine Schonewille"
__copyright__   = "Copyright 2026, TrinityX [TRIX Daemon]"
__license__     = "GPL"
__version__     = "1.0"
__maintainer__  = "Antoine Schonewille"
__email__       = "antoine.schonewille@clustervision.com"
__status__      = "Production"

import re
from collections import Counter

import yaml

from trixd.common.errors import BadRequest
from trixd.utils import files

# What stands where a secret is held, and what a caller sends back to keep it.
HIDDEN: str = "<secret>"

# A setting is a secret by how its name ends, so one a later Alertmanager adds is hidden
# rather than shown. A name ending in _file is a path, and ends in none of these.
SECRET_ENDINGS: tuple = ("password", "secret", "token", "key", "credentials",
                         "webhook_url", "slack_api_url")
# An address that is itself the credential, by the setting it sits under.
SECRET_URLS: tuple = (("webhook_configs", "url"), ("slack_configs", "api_url"))
# Every header under this one is a credential for a proxy.
SECRET_UNDER: str = "proxy_connect_header"
# An address carrying an account and its password.
USERINFO = re.compile(r"://[^/\s:@]*:[^/\s@]*@")

# Mappings whose keys are label names an administrator chose, not settings.
LABELS: tuple = ("match", "match_re", "source_match", "source_match_re", "target_match",
                 "target_match_re")

# Stands for no value held, which None cannot: a setting may hold null.
MISSING = object()


class _Loader(yaml.SafeLoader):
    """
    YAML as Alertmanager reads it: a time such as 21:00 or a range such as 1:5 is the text
    written, where YAML 1.1 makes a base-60 number of it, and a date stays text too.
    """


class _Written(str):
    """
    A number or switch in another spelling than ours, such as 007 or yes. Alertmanager reads
    a password or a label as the text written, so it goes back unquoted and unchanged.
    """
    tag: str = ""


class _Dumper(files.SAFE_DUMPER):
    """
    The document's dumper, which knows what is kept as written.
    """


def _plain(loader: yaml.SafeLoader, node: yaml.Node):
    """
    A number or switch, unless writing it back would change its text.
    """
    text = loader.construct_scalar(node)
    if ":" in text:
        return text
    value = yaml.SafeLoader.yaml_constructors[node.tag](loader, node)
    if text == (str(value).lower() if isinstance(value, bool) else str(value)):
        return value
    kept = _Written(text)
    kept.tag = node.tag
    return kept


_Dumper.add_representer(_Written, lambda dumper, kept: dumper.represent_scalar(kept.tag, str(kept)))
_Loader.add_constructor("tag:yaml.org,2002:int", _plain)
_Loader.add_constructor("tag:yaml.org,2002:float", _plain)
_Loader.add_constructor("tag:yaml.org,2002:bool", _plain)
_Loader.add_constructor("tag:yaml.org,2002:timestamp", yaml.SafeLoader.construct_scalar)


def load(text: str) -> dict:
    """
    The file's text as a document. Raises yaml.YAMLError or ValueError for what is not one.
    """
    document = yaml.load(text, Loader=_Loader)  # nosec B506  # a SafeLoader subclass
    if not isinstance(document, dict):
        raise ValueError("it does not hold a mapping")
    return document


def dump(document: dict) -> str:
    """
    The document as the file's text, its keys in the order they were held.
    """
    return yaml.dump(document, Dumper=_Dumper, default_flow_style=False,
                     sort_keys=False)


def _secret(name: str, under: str) -> bool:
    """
    Whether the setting `name`, in the mapping or list of mappings called `under`, is one.
    """
    if under in LABELS:
        return False
    return (under == SECRET_UNDER or name.endswith(SECRET_ENDINGS)
            or (under, name) in SECRET_URLS)


def hidden(value, name: str = "", under: str = ""):
    """
    The same document with every secret replaced by the placeholder.
    """
    if _secret(name, under):
        return HIDDEN
    if isinstance(value, dict):
        return {key: hidden(held, str(key), name) for key, held in value.items()}
    if isinstance(value, list):
        return [hidden(one, name, under) for one in value]
    if isinstance(value, str) and USERINFO.search(value):
        return HIDDEN
    return value


def secrets(value, shown) -> list:
    """
    Every text `shown` hides of `value`, for keeping them out of what a caller is told.
    """
    if shown == HIDDEN:
        shown = None
    if isinstance(value, dict):
        return [found for key, held in value.items()
                for found in secrets(held, shown.get(key) if shown else None)]
    if isinstance(value, list):
        return [found for index, held in enumerate(value)
                for found in secrets(held, shown[index] if shown else None)]
    return [value] if shown is None and isinstance(value, str) and value else []


def _carries(value) -> bool:
    """
    Whether the placeholder stands anywhere in what was sent.
    """
    if isinstance(value, dict):
        return any(_carries(one) for one in value.values())
    if isinstance(value, list):
        return any(_carries(one) for one in value)
    return value == HIDDEN


def _named(entry) -> bool:
    """
    Whether a list entry says which one it is, as a receiver does.
    """
    return isinstance(entry, dict) and isinstance(entry.get("name"), str)


def _paired(sent: list, held: list, shown: list, where: str) -> list:
    """
    For each entry sent, the entry held that it continues and that entry as it is shown, or
    (MISSING, None). A named entry continues the one of its name. A nameless one continues
    the one it is shown as, or else the only one left; a guess is refused instead.
    """
    pairs = [(MISSING, None)] * len(sent)
    for index, one in enumerate(sent):
        same = [at for at, other in enumerate(held)
                if _named(one) and _named(other) and other["name"] == one["name"]]
        if len(same) == 1:
            pairs[index] = (held[same[0]], shown[same[0]])
    ours = [index for index, one in enumerate(sent) if not _named(one)]
    theirs = [index for index, one in enumerate(held) if not _named(one)]
    for index in list(ours):
        match = [at for at in theirs if shown[at] == sent[index]]
        if index not in ours or not match:
            continue
        alike = [at for at in ours if sent[at] == sent[index]]
        if len(alike) != len(match) and _carries(sent[index]):
            raise BadRequest(f"{where}[{index}] is shown the same as {len(match)} of the "
                             f"entries held, and {len(alike)} were sent, so which secrets "
                             f"it keeps cannot be told; send them in full")
        for mine, other in zip(alike, match):
            pairs[mine] = (held[other], shown[other])
            ours.remove(mine)
            theirs.remove(other)
    left = [index for index in ours if _carries(sent[index])]
    if len(left) == 1 and len(theirs) == 1:
        pairs[left[0]] = (held[theirs[0]], shown[theirs[0]])
    elif left:
        raise BadRequest(f"{where}[{left[0]}] carries {HIDDEN}, and which entry held it "
                         f"continues cannot be told; send its secrets in full")
    return pairs


def taken(sent, held, shown, where: str = "", merge: bool = True):
    """
    What the file is to hold where `sent` arrives over `held`, which is shown as `shown`.

    A placeholder keeps what is held. A mapping merges into the one held and a null in it
    removes the key; a list replaces the one held, each entry of it whole.
    """
    if sent == HIDDEN:
        if held is MISSING:
            raise BadRequest(f"{where} is {HIDDEN}, and no value is held there to keep")
        return held
    if isinstance(sent, dict):
        if not (isinstance(held, dict) and isinstance(shown, dict)):
            held, shown = {}, {}
        result = dict(held) if merge else {}
        for key, value in sent.items():
            if merge and value is None:
                result.pop(key, None)
            else:
                result[key] = taken(value, held.get(key, MISSING), shown.get(key),
                                    f"{where}.{key}" if where else str(key), merge)
        return result
    if isinstance(sent, list):
        if not (isinstance(held, list) and isinstance(shown, list)):
            held, shown = [], []
        pairs = _paired(sent, held, shown, where)
        return [taken(one, *pairs[index], f"{where}[{index}]", False)
                for index, one in enumerate(sent)]
    # What came back as it was shown is still what was written, not a text to quote.
    return held if isinstance(held, _Written) and sent == held else sent


def reads(value, place: tuple = ()) -> Counter:
    """
    Every setting that names a file Alertmanager reads, by where it is and what it names.
    A named entry is placed by its name, so a path moved to another receiver is another.
    """
    found: Counter = Counter()
    if isinstance(value, dict):
        for key, held in value.items():
            if str(key).endswith("_file") or key == "templates":
                found[(".".join(place + (str(key),)), repr(held))] += 1
            elif key not in LABELS:
                found += reads(held, place + (str(key),))
    elif isinstance(value, list):
        for one in value:
            found += reads(one, place + ((one["name"],) if _named(one) else ()))
    return found
