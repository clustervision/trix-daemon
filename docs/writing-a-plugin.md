<!--
This code is part of the TrinityX software suite
Copyright (C) 2026  ClusterVision Solutions b.v.

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
GNU General Public License for more details.

You should have received a copy of the GNU General Public License
along with this program.  If not, see <https://www.gnu.org/licenses/>
-->

# Writing a plugin for trixd

A plugin declares the endpoints it wants. The daemon serves exactly those, and
builds the permission check, the request validation and the published schema from
the same declaration. A plugin cannot expose an endpoint its manifest does not
name, and no user endpoint can exist without naming the lowest role it admits.

The tables below say what the loader checks. The coding notes under "backend.py"
are conventions the loader does not check. If this page disagrees with the code,
the code is right and this page is a bug. The terms used here are explained in the
README's "Words used here".

## Start from something that loads

```
/trinity/local/python/bin/python3 -m trixd.server plugin new hello --config /trinity/local/trixd/daemon/config/trixd.ini
```

That writes `manifest.yaml`, `backend.py`, `__init__.py` and a README into the
custom plugins directory, `[PLUGINS] CUSTOM_DIRECTORY` (`/trinity/local/trixd/custom_plugins` on
a controller). It loads as it stands, so the first thing you do is see it work and then
edit it into shape.

Plug it in without restarting the daemon. Plugin control needs rootus, so get a
token for the ini account first; on the controller the plain listener answers on the
loopback too:

```
TOKEN=$(curl -s -X POST http://127.0.0.1:7071/api/v1/auth/token \
        -H 'Content-Type: application/json' -d '{"username":"<ini account>","password":"<its password>"}' \
        | python3 -c 'import sys, json; print(json.load(sys.stdin)["token"])')
curl -X POST http://127.0.0.1:7071/api/v1/system/plugins/hello/reload -H "x-access-tokens: $TOKEN"
```

Two things to know before you rely on it:

- **Where a plugin lives decides whether it survives an upgrade.** The shipped plugins
  are in `[PLUGINS] DIRECTORY`, inside the installed package, which an upgrade
  replaces. Custom plugins go in `CUSTOM_DIRECTORY`, which an upgrade leaves alone. A custom
  plugin cannot take a shipped plugin's name: it is skipped, with a warning in the log.
- **A restart loads only the plugins `[PLUGINS] ENABLED` lists.** Add yours there, or a
  plugin plugged in by hand is gone after the next restart.

While you are writing one, `[PLUGINS] AUTO_RELOAD = yes` in `trixd.ini` saves the reload
call: after a restart of the daemon, a plugin in `CUSTOM_DIRECTORY` is loaded again a few
seconds after you save its `.py` or `.yaml` files. A save that does not load is refused
once, with the reason in the log and in the plugin list, and the version that was serving
keeps serving. A new plugin is still plugged in only where `ENABLED` lists it or lists
nothing, and one you unplugged stays unplugged. It is off by default.

## The two files

`docs/manifest.schema.json` is the manifest format as a JSON Schema. An editor with a
YAML language server checks a manifest as it is typed when its first line is
`# yaml-language-server: $schema=<path to docs/manifest.schema.json>`. The API every
shipped plugin serves, with the role each route needs, is in `docs/openapi.json`.
After changing a manifest or a route, run `python tools/build_schemas.py`: a unit test
fails while the two documents and the code disagree.

A plugin is a directory holding `manifest.yaml` and a backend module. A single
Python script also loads, if it defines a class named `Plugin` with an `endpoints`
list of the same entries a manifest has (and optionally `name`, `schemas` and
`hooks`); its methods are the handlers. A Luna plugin, which has methods and no
`endpoints`, is refused until that list is added.

### manifest.yaml

| Field | Meaning | Required |
|---|---|---|
| `plugin` | the name, which must match the directory. Lower case, digits and dashes, starting with a letter: any other name still loads, with a warning in the log, because the published schema and an editor reading it do not accept it | yes |
| `backend` | the module holding the `Backend` class, default `backend` | no |
| `description` | one or two lines, for whoever reads the manifest | no |
| `schemas` | request bodies, each a set of at least one field, built once at load. A field's rule may carry `type` (`string`, `integer`, `number`, `boolean`, `date`, `object`, `array`; default `string`), `items` for what an array holds, `optional`, `pattern`, and a `description` and an `example`, which the docs page shows; any other key or type is refused | no |
| `endpoints` | what to serve | yes |
| `hooks` | changes published elsewhere that the plugin acts on | no |

Each endpoint:

| Field | Meaning | Required |
|---|---|---|
| `path` | under `/api/v1/<plugin>/`, with `<name>` for a variable; never `{name}`, which is refused | yes |
| `methods` | any of `GET`, `POST`, `PATCH`, `DELETE` | no, default `[GET]` |
| `minimum` | the lowest role admitted: `none`, `reader`, `operator`, `manager`, or `rootus` for the ini account only | yes, and only, on a user-token route; `public`, `forward` and `token: node` check no role and are refused with one. A render with no `serve` answers no route and may leave it out |
| `handler` | the method on the backend that answers | yes, unless `render` |
| `schema` | a name from `schemas`; the body is validated against it before the handler runs. A field the schema does not declare is not handed to the handler, and the log names it, by name only, in a warning | no; only POST and PATCH carry a body |
| `token` | `user`, or `node` to accept only that node's own token, which the path has to carry as `node`, `name` or `hostname` for the gate to bind it to | no |
| `public` | no token at all | no |
| `render` | a derived output; see "Renders" | no |
| `forward` | hand the request on as sent; the service behind decides who may (the luna plugin) | no |
| `replicate` | make this call on the other controller too, for a write whose result no replicated table and no render brings across; see "Reaching the other controller" | no, and only on a route that writes |
| `websocket` | a WebSocket, opened by a `GET`; see "A WebSocket endpoint" | no |
| `summary` | one line for the published document | no |
| `description` | Markdown for `/api/v1/docs`: what the route does, what to send, what comes back | no, but see below |
| `params` | each path variable: `description` and `example`. A path variable is always a string, so a `type` other than `string` is refused | no |
| `query` | each query parameter the handler reads: `type` (`string`, `integer`, `boolean`), `description`, `example` | no |
| `request_example` | an example body | no |
| `response` | what a success answers: `description`, `example`, and `media_type` when it is not JSON. `media_type` labels the documented example only; it does not change what the route sends | no |
| `errors` | status: when this route's own work answers it, such as `404` or `502`; 401 and 403 are added for you | no |

### backend.py

One class named `Backend`, one method per declared handler. By convention every
method has annotated parameters and return type, and a docstring that opens and
closes on its own line.

```python
from trixd.common.errors import NotFound

PLUGIN: str = "hello"


class Backend:
    """
    What this plugin is for.
    """

    def get_thing(self, name: str, caller=None) -> dict:
        """
        One thing, or 404.
        """
        if name != "known":
            raise NotFound(f"no thing named {name}")
        return {"name": name, "asked_by": caller.name}
```

A handler is given only the arguments it declares:

- a path variable, under its own name;
- `body`, the validated request body as a dict, and `None` on a verb that carries
  none, which is how one handler serves both a read and a write;
- `caller`, who is asking: a `trixd.core.security.gate.Caller`, with `.name`,
  `.role`, `.kind` (`user` or `node`) and `.rootus`;
- `request`, the request itself, for a handler that needs its headers - which is how
  a route acts as the person behind it; see "Calling Luna as a person".

What the handler returns becomes a JSON 200. To answer anything else, raise one of
the errors in `trixd/common/errors.py` (`BadRequest` 400, `NotFound` 404,
`BackendFailure` 502, `ServiceUnavailable` 503 and the rest); any other exception
becomes a 500, with the detail in the log.

**Never a mutable default.** `def act(self, data: dict = {})` creates one
dictionary at definition time and shares it across every call for the life of the
process. Write `data: dict = None`.

### A WebSocket endpoint

`websocket: true` serves a socket rather than a request. A browser cannot put a token
on the upgrade, so the daemon accepts the socket and reads the **first message, as
text, as the token**. It is judged as a route's token is - the same `minimum`, `token`
and audit trail - and a refusal, or no first message within five seconds, closes the
socket with 1008 and the reason. `public: true` skips that, and has to be argued for
as on any route.

The handler is a coroutine taking `websocket`, the **accepted** socket, and `caller`;
it reads, writes and closes it, and never accepts it again. It also takes the path
variables and declared query parameters, and nothing else. A plugin holds at most 64
open sockets, judged or not, and one more is closed with 1013. A message is at most
`[API] MAX_MESSAGE` (1 MiB by default); a larger one closes the socket with 1009.

**A socket outlives its route.** On an unload or a reload the routes go, but an open
socket stays with the backend that was let go of. The loader calls that backend's
`close()` if it has one, once, from a worker thread and not on the event loop, and
calls it the same way on every loaded backend when the daemon is stopped or
restarted: close the sockets from there by handing the close to the loop, for instance
`asyncio.run_coroutine_threadsafe(websocket.close(1012), loop)`. A `close()` that
fails is logged and changes nothing else.

## What gets you refused

The loader refuses a plugin as a whole rather than serving half of it. On a
refusal the plugin already serving keeps serving, routes and renders alike, and
a refused reload leaves its trigger and its node source registered as well; the
reload endpoint answers 409 with the reason.

| Check | Outcome |
|---|---|
| the plugin is named `luna` | refused; that name is the pass-through to Luna |
| the manifest calls itself something other than its directory | refused |
| the manifest is not a mapping, does not parse, or names no plugin | refused |
| a user endpoint declares no minimum role, or one not on the ladder | refused; only a render with no `serve` may leave it out |
| a path carries `{` or `}` | refused; a variable is written `<name>` |
| an endpoint names a handler the backend does not have | refused |
| an endpoint names no handler and is not a render | refused; nothing would answer it |
| an endpoint's `token` is anything but `user` or `node` | refused; the gate knows no other kind |
| a schema does not parse, or a verb is not one of the four | refused |
| a schema declares no fields | refused; every body would be accepted and reach the handler empty |
| a schema field has a `type` or `items` that is not one of the seven, or a key that is not a rule's | refused; the first was checked as a string and the second dropped, both in silence |
| a schema field's rule is not a mapping of the rule's own keys | refused |
| an endpoint names a `schema` the manifest does not declare, or declares one on `DELETE` | refused; there is nothing to check a body against, or no body to check |
| a `params` entry declares a `type` other than `string` | refused; a path variable reaches the handler as text |
| a `params` entry names a variable the path does not have | refused; the document would show a parameter no call can send |
| a path variable is named `body`, `caller` or `request` | refused; that is how a handler is given its body, its caller and the request |
| a `query` parameter is named as one of those three, as a path variable of the same endpoint, or as anything that is not a plain identifier, or has a `type` that is not `string`, `integer` or `boolean` | refused |
| an `errors` entry documents a status outside 400 to 599 | refused |
| a render names no producer on the backend, or a `coalesce` that is not a duration | refused |
| a render's producer is `async def`, or cannot be called with no arguments | refused; the engine calls it with none and never awaits it |
| a render's `serve` is anything but `json` | refused; whatever it named would be served as JSON |
| a render declares no `inputs`, or one with an empty segment such as `luna.` | refused; nothing would wake it |
| a render also declares a `schema`, or a verb other than `GET` and `HEAD` | refused; the reader is handed neither |
| a render declares a path variable or a query parameter | refused; the reader takes no arguments, so one document would answer for every value |
| a render declares `reconcile: false` and no `serve` | refused; it writes nothing and answers no route, so nothing it did could be observed |
| a render declares `reloads` and is not a reconcile | refused; only a reconcile reaches a service |
| an endpoint is `public: true` or `forward: true` and also `token: node` | refused; neither is served with a guard to ask for the token |
| an endpoint declares a `minimum` and is `public: true`, `forward: true` or `token: node` | refused; no role is checked on those, so the role would admit everyone |
| an endpoint takes `token: node` and its path carries no `node`, `name` or `hostname` | refused; the gate would have nothing to bind the token to, so one node's token would answer for another |
| a `replicate` endpoint only reads, or is also a render, `forward: true` or `public: true` | refused; a read has nothing to carry, and the other three are already carried or must not be |
| a `replicate` endpoint serves a read alongside its write | refused; replication is applied per verb, so the read would write an outbox row on every call |
| a `replicate` endpoint declares a `query` parameter | refused; it would be written down as naming what the call is for, so two calls for one node would not be kept in order |
| a `replicate` handler needs `caller` or `request`, or needs `body` on a route with no `schema` | refused; the other controller hands over the path variables and a declared body only, so give the argument a default |
| a `replicate` handler is `async def` | refused; the other controller calls it without awaiting it, so the work would not happen there and the call would still read as applied |
| a `hooks` entry is not named `<source>.<object>.<event>`, or names a missing handler | refused |
| an endpoint handler takes a positional-only argument the route could not fill | refused; everything is handed over by keyword |
| a hook handler takes a positional-only argument the payload could not fill | refused |
| a path is already served by another plugin | refused, naming the other |
| a script's `Plugin` class declares no endpoints | refused; it serves nothing |
| the backend's `close()` is `async def` | refused; it is called from a thread and would never be awaited |
| a `websocket` endpoint with a verb other than `GET`, or also a `render`, `forward`, `replicate` or `schema` | refused; a socket is none of those |
| a `websocket` endpoint with a `request_example`, `response` or `errors` | refused; a socket is not in the published document |
| a `websocket` endpoint with a path variable or query parameter named `websocket` | refused; that is how the handler is given the socket |
| a `websocket` handler that is not `async def`, or does not take `websocket` | refused; a plain function would hold the event loop for as long as the socket is open |

## Permissions

Every user holds one role on a ladder, `none < reader < operator < manager`, and every user
endpoint declares the lowest role it admits. The gate compares the two and nothing
else. A path that is read at one level and changed at another is two endpoints:

```yaml
  - path: rules
    methods: [GET]
    minimum: reader
    handler: rules
  - path: rules
    methods: [PATCH]
    minimum: manager
    handler: rules
    schema: rules
```

As a rule, a read admits `reader`, a `POST` under `.../actions/...` admits
`operator`, and a change of configuration needs `manager`. A setting that names a
command the daemon runs, or a path it writes, needs `rootus`: the daemon runs as
root. The ini account is rootus, and a route with `minimum: rootus` admits it
alone; the other controller is no exception, because it signs in with that same
account and is judged on it.
Everyone else holds what the `principal` table says, and a user with no row is
`none`, which may sign in and read nothing. A unit test refuses a shipped plugin
whose read admits `none`. A manager or rootus gives a user a role:

```
curl -X PUT http://127.0.0.1:7071/api/v1/identity/users/harry \
     -H "x-access-tokens: $TOKEN" -H 'Content-Type: application/json' \
     -d '{"role": "operator"}'
```

## Acting on a change at Luna

A call made through `/api/v1/luna/...` is forwarded unchanged, and once Luna has
answered 2xx the daemon looks at what was asked. A plugin that wants to act on a
node being renamed, moved between groups or deleted declares it:

```yaml
hooks:
  luna.node.update: node_updated
  luna.node.delete: node_deleted
```

An event is named `<source>.<object>.<event>`: who publishes it, what it is about and
what happened. The daemon checks that shape and nothing else, so the events that exist
are whatever the plugins publishing them say they are. Subscribing to one nobody
publishes is not an error; the handler simply never runs.

The handler runs on the task queue, after the caller has its answer, with the
payload as keyword arguments: `node_updated(name, newnodename="", group="")`
and `node_deleted(name)`. While the handlers run no render can run, and once they
have all run, the renders that read the object are woken, so a reconcile never
races a handler that is moving a file. A handler must be idempotent: Luna's own
hooks may already have done part of the work.

Only calls made through the pass-through are seen this way. A change made at Luna
directly reaches a plugin through its renders, when Luna's table hashes show it:
on an HA master within the hour the poller compares them on, and on a single
controller only when trixd next starts.

## Calling Luna

A plugin reaches Luna either as trixd itself or as the person behind the request, and
the two never mix. Whose work it is decides which:

| Whose work | From `trixd.plugins.luna` | Luna sees |
|---|---|---|
| trixd's own: a render, a hook handler, a task nobody asked for as themselves | `client()`, `get_token()`, `get_credentials()` | its administrator, the account `luna.ini` names: rootus there |
| a person's: a route handler acting for whoever called it | `persons.caller`, `persons.call`, `persons.may`, `persons.get_token` | that person, with their own Luna token, so Luna's rights for them decide |

A route acting for a person never uses the client or `get_token()`: that would hand the
person rootus at Luna, whatever Luna allows them. `get_token()` and
`persons.get_token(person)` share a name, not an owner: the first is trixd's token, the
second the person's. `get_token_for(username, password)` signs in as an account the
plugin holds the password for, and is never a way to act as the person behind a request.

### Calling Luna as a person

`trixd.plugins.luna.persons` offers three methods, each usable on its own, none needing
another called first:

- `persons.call(person, method, path, body=b"", headers=None)`: one request to Luna as
  the person, answered with Luna's response.
- `persons.may(person, table, names, bit)`: which of the named objects the person may
  not read, change or operate (`r`, `w`, `x`), or change the hardware of (`h`, on a node
  or group), as `{name: refusal}` in Luna's words.
- `persons.get_token(person)`: the person's own Luna token, for a plugin that does
  something with Luna other than these calls, such as handing it to a client of its own.

```python
from trixd.common.errors import Forbidden
from trixd.plugins.luna import persons

def drain(self, body, request):
    person = persons.caller(request.headers)
    if person is None:
        raise Forbidden("draining is done as a person, with their own trixd token")
    refused = persons.may(person, "node", body["nodes"], "x")
    if refused:
        raise Forbidden("; ".join(refused.values()))
    for name in body["nodes"]:
        answer = persons.call(person, "GET", f"config/node/{name}")
```

`persons.caller` is the person behind a user's trixd token, and `None` for no token, one
trixd cannot verify, rootus, a node or a token Luna minted: the plugin decides what those get.
The token is the one in `~/.luna/token`, else one signed in for with the person's own
`~/.luna/luna.ini`, else one the `[DELEGATE:LUNA]` account obtains on their behalf, and
requests go where a person's calls go. `call` alone drops a kept token Luna refuses and
sends the request once more; a second refusal is a 401 asking the person to sign in at
Luna, and Luna not answering is a 503. That 401, and every other one asking for the
person's own Luna sign-in, carries `WWW-Authenticate: Bearer realm="luna"`, which no
401 of trixd's own does: a client reads it as "send this person to sign in at Luna"
(`POST /api/v1/luna/token`), not "sign in to trixd again". `get_token` hands over
what it found and drops nothing. `may` asks Luna once what the person holds and is
empty when every name is held; when Luna will not say, it raises Luna's own status and
message. The cluster is one row: ask for it as
`persons.may(person, "cluster", ["cluster"], "w")`. `h` is Luna's hardware right, as
its gate decides a write to a hardware field: `w` on the object, then rootus, admin or
a usergroup with the hardware flag. A luna2-daemon too old to answer that right
(no `hardware_access` in `_access`) fails closed: `may` raises a 502 asking for
luna2-daemon to be updated, and never falls back to another bit. All three block, so an
`async` handler runs them in the worker pool.

## Shelling out

Every subprocess goes through `trixd.utils.shell`: an argument list, never a shell
string, always a timeout, and the exit code returned. A name that arrives in a
request is one argument and can never become a command. The value after
`--password` and similar flags is hidden in the log.

```python
from trixd.utils import shell

result = shell.run(["obol", "-J", "user", "show", name], timeout=20)
if not result.ok:
    raise NotFound(f"no user named {name}")
```

## Storing something

A plugin's settings go in the `declaration` table, keyed by plugin, kind and name,
as a document. It is copied to the other controller of an HA pair.

```python
from trixd.utils import declarations

settings = declarations.read(PLUGIN, "settings", "", {"interval": "60s"})
declarations.write(PLUGIN, "settings", "", body)
```

Every verb that changes a document writes against the version it read, so two callers
changing one key cannot overwrite each other's change unseen. Where one key is written
faster than it can be read, the caller is refused `503` rather than answered `200` for a
document that was not stored - so a handler that stores something should let that refusal
reach its caller rather than catching it.

## Renders

A render is an output computed from inputs. It does one of two jobs, and `reconcile`
is how the manifest says which: a **pure render** builds a document in memory and
serves it, such as the Prometheus target list; a **reconcile** makes files on disk
agree with the state and reloads whatever reads them, such as the slurm files. The
daemon redoes either when an input changes and answers every later poll from what it
last produced.

A read never produces. The route behind a `serve` is a reader that hands back the
last result, so a GET reaches no file and no service however much its producer
writes - which is why a reconcile may serve as well, and what it serves is then a
report of its last run rather than the document itself.

```yaml
  - path: renders/targets
    methods: [GET]
    minimum: reader
    render:
      inputs:    [luna.node, luna.network]
      coalesce:  2s
      serve:     json
      reconcile: false
```

| Field | Meaning |
|---|---|
| `inputs` | what wakes it: `luna.` and one of Luna's own table names (`luna.node`, `luna.group`, `luna.nodeinterface`, `luna.ipaddress`, `luna.network`, and any other table Luna hashes), or the name of one of this plugin's own declarations when a new one arrives from the other controller. At least one is required: a render with none produces at start-up and then never again |
| `coalesce` | how long a burst of changes is gathered, default `2s` |
| `serve` | `json` to answer GET with what was produced; without it the render answers no route at all |
| `reconcile` | `true` where producing writes files or reloads a service, `false` where it only builds a document. Left out, a render that serves nothing is taken as a reconcile and one that serves is not - so say it on a reconcile that also serves, which neither half derives |
| `reloads` | the services a reconcile reloads. Reload only where the content generated differs from what is on disk: both controllers write one file on shared storage, so a reload on every pass costs twice and a boot storm costs once per node |

Declare the table that *carries* what the producer reads, including a table it
reaches only through a field Luna assembles for it, and declare the table rather
than the field. A wake carries no data: the render is told only that something
moved and its producer re-reads Luna for the truth, so a declaration keeps
working when a table gains, loses or renames a column.

The backend provides `render_<path with dashes and slashes as underscores>`, or
whatever `handler` names, taking no arguments. Every render runs once at startup.
A change wakes it at once, and changes landing within the next `coalesce` wake it
once more when that window closes, so the last one is never lost. Renders run one
at a time. A render that fails keeps its previous output and records the error,
which `/api/v1/system/health` reports, and is produced again on the next pass of
the Luna hash fallback, so a producer that failed while its source was away does
not stay failed.

A producer must never wait for something slow, since every render waits behind it.
One that cannot run now, such as one finding a lock held, asks for one more run
instead, `renders().again("<plugin>/<path>", seconds)`, and raises `NotNow`, both
from `trixd.core.render.engine` (`current as renders`). Asked again before then, it
is still one run. A render put off this way is not failed: it keeps its output and
its error as they were and is logged at INFO, and once it has been put off for a
minute without rendering, that is said once as a warning.

Writing files is the producer's own job. Write through `trixd.utils.files.write` or
`write_yaml`, which go through a temporary file and a rename, so no reader sees a
half-written file; and produce the same bytes from the same inputs, so two
controllers agree without talking to each other.

## Reaching the other controller

Each controller of an HA pair runs its own trixd with its own database, and three
different things decide whether a write of yours reaches the other one. They are not
interchangeable, and most plugins want the first.

**A declaration crosses as state.** The sweep asks each peer in `[REPLICATION] PEERS`
for one hash per replicated table - `GET /system/replication/hashes`, which is
`principal` and `declaration` and nothing else - reads the documents of a table that
differs, from `/system/replication/table/<name>`, and keeps whichever copy carries the
higher `version` - the later write, where the versions are equal. A controller that was
switched off is therefore brought up to date by the first pass after it comes back,
however many changes it missed. Passes run every `[REPLICATION] INTERVAL`, and
`POST /system/replication/sweep` runs one now. A plugin gets all of that by keeping
its settings as declarations and doing nothing else; see "Storing something". Delete
one with `declarations.forget`, which leaves a marker the peer reads as the deletion:
a row deleted outright is copied back by the peer, which still holds it.

**A file on shared storage is one file, and needs no replication.** Where the installer
puts a plugin's output on the shared mount - the genders file and the slurm files are
reached through it on a pair - both controllers write the same inode, and declaring
`replicate` on the route that writes it only has the peer write the same bytes again.
Such a file is written in place, through `trixd.utils.blocks`, which keeps the owner,
group, mode and inode the installer gave it, and keeps whatever the file's other writers
left outside our block; a path the installer made a symlink into that mount is written
through the link, with `put(..., follow=True)`. The temporary file and rename under
"Renders" is for a file this daemon alone writes: over a shared one it hands the file
this process's own ownership and swaps it out from under the other controller. Nothing
in trixd works out which kind a path is, so read the layout on the cluster rather than
assuming either.

**A write that landed here alone has to be sent.** With `replicate: true` on the
endpoint, and once its handler has returned, the call - the path variables and the body,
not the request - is written to the `outbox` table once per peer and offered to the
peer's `POST /system/replication/apply`, which calls the same handler there rather than
re-entering the route, so there is nothing that can loop. The row stays until the peer
takes it: a peer that is away is offered it again, with a growing gap between offers,
for as long as that lasts; one that answers without doing the work is given up on once it
has owed the row for an hour; and a 4xx that is not 401 or 403 - a peer that does not
serve this endpoint, say - is terminal at once. A row given up on or refused is kept for a
day, and then let go of together with the later calls for that node it was holding.
Calls to an endpoint whose path names nothing reach the peer in the order they were made:
each waits behind the plugin's earlier ones still to be sent, and behind none it refused.
`GET /system/replication/owed` lists what is still owed, and `/api/v1/system/health`
counts it under `owed` for a monitor. Where
`[REPLICATION]` names no peers, or is switched off, nothing is written down and the
answer says so. The flag is the author's, read from the manifest alone: no setting gives it
to a route that does not declare it. It carries a plugin's own writing endpoint and nothing
else: not a render, nor what a hook's handler does, nor `/system/notify` and `/system/bulk`,
which act on the controller that was called and tell no peer.

**The outbox carries intents, and nothing compares afterwards.** Once a row has been
sent, refused or let go of, nothing asks again what the peer holds, because the sweep
compares `principal` and `declaration` and no plugin's files. A call the peer never
applied is a difference the pair then keeps until somebody acts on that object again, and
the log line and the `owed` row are its only account. So prefer a declaration, or one
shared file, wherever the choice is there to make.

**A plugin whose files are a controller's own compares them itself.** The prometheus
plugin does, for the hardware rule files: a background trigger asks each peer which
files it holds (`GET /api/v1/prometheus/hw-rules-held`, names and digests, no file
parsed), copies the ones this controller lacks for a node Luna holds here, and counts the
ones that differ, which `/api/v1/system/health` publishes from the trigger's `counts`.
`trixd.core.replication.peering.read` is the read it uses: the peer's own token, the
cluster CA, a bound on the bytes taken, and `None` from a peer that does not serve the
route, which is what an older build answers. A write made that way goes through no
replicating route, so it is never sent back.

**What a replicating handler has to be.** It is idempotent: delivery is at least once,
and while a repeat is answered with what was answered the first time, that record is held
in memory and a restart empties it. It is called with its path variables and `body`
alone, so a parameter such as `caller` needs a default, and who asked on the other
controller does not reach it; the body is checked against the endpoint's declared schema
there as it is here. An answer carrying `changed: false` sends nothing, being the peer
already holding what was asked for. A handler that did not do the work says what it left
undone in `skipped`, as a sentence: a non-empty string there is read as not done and the
row is offered again, while a count or a list under that key reads as the whole call
having been applied. A handler answering a dict gets a `replicated` block added to it,
saying what became of the call at each peer.

## Queued work

Anything that outlives its request goes on the queue, so a slow command never holds
a request. There is one worker for the whole daemon, shared by every plugin and the
Luna hooks, and it runs one task at a time; a task left unfinished by a restart is
run again at the next start.

```python
from trixd.core import tasks


def run_task(task: str, param: str) -> str:
    """
    What the worker runs: return a message, or raise to mark the task failed.
    """
    return f"{task} {param} done"


tasks.register(PLUGIN, run_task)                         # at import
identifier = tasks.submit(PLUGIN, action, param, caller.name)
```

The caller polls whatever route you declare for it; the services plugin uses
`status/<request_id>`. Register under the plugin's own name, as above: that is the queue
a reload replaces and an unplug takes back, and a plugin's handler is refused under any
other name.

Work that runs for hours does not go on the queue: the queue is one worker, a task
holds it for as long as it runs, and a restart of trixd kills the task with the
daemon's control group and runs it again from the start. The osimage plugin runs an
hours-long build as a child process instead, started with `subprocess.Popen` in a
session of its own and supervised by a background trigger the plugin registers in its
`install()`. The child keeps a job directory of its own and talks to the daemon through
files alone. A restart of trixd mid-build is the operator's doing and is not handled: the
trigger leaves a job recorded as running that the daemon holds no process for as it is, and
the cancel route clears it. The same trigger tells the caller how the build goes, by posting
its lines to Luna's status stream in batches and keeping how far it got in the job's own
state file. Delivery is at least once: a crash between Luna
taking a batch and the offset being written sends that one batch again. The route a
caller with a deadline hits does the least it can before answering: Luna's `create`
checks the body, writes the job and starts the build inside the five seconds Luna waits,
and leaves every slow step to the build, reading the sources and probing the controller
included; a refusal found there is the reason the build failed, which the trigger tells
the caller as it would any failed build. What the sources are is the controller's to say
too, a `mirrors` map keyed by the record's distribution, release and architecture, held in
the YAML file the `mirrors_file` setting names or else in the `mirrors` setting, looked up at the accept when the body names none, so the body Luna sends needs no source of its own;
with no entry the build runs the books with no source named and they build from what
they hold. What the build runs is a setting, so the chain around a build can be exercised
with a `builder` that only says a few lines, or says them and fails, before any real
build exists.

## Documenting a route

Whoever reaches `/api/v1/docs` should be able to call the route from what it says there:
what it does, what to send, what comes back, and what can go wrong. Who may call it, and
the 401 and 403 its gate can answer, are added from `minimum` and `token` for you. Take
the examples from a real call, not from memory.

```yaml
  - path: hw-rules
    methods: [GET]
    minimum: reader
    handler: list_hw_rules
    summary: Every node's hardware rules, or some nodes'
    description: |
      What trixd holds for every node, or for the nodes named in `nodes`. A node asked
      for and not held is listed with `exists: false`.
    query:
      nodes: {description: "Comma-separated node names; leave it out for every node held", example: "node001,node999"}
      detail: {description: "no, false or 0 leaves out each rule file and keeps the count", example: "no"}
    response:
      description: One entry per node
      example:
        nodes:
          - {node: node001.cluster, exists: true, rules: 8}
          - {node: node999, exists: false}
```

A `query` entry becomes a real parameter: the page shows it, FastAPI checks its type, and a
handler that takes an argument of that name receives it. A manifest that documents a path
variable its path does not have, or a query name the binder uses itself (`body`, `caller`,
`request`), is refused.

## Before you call it done

- `trixd plugin check <directory>` prints `would load`. It needs no running daemon and
  no `trixd.ini`, so it fits a pipeline: it parses the manifest, imports the backend,
  and checks every handler and hook exists and takes the path variables its route has.
  It exits 1 and lists every problem otherwise.
- It loads, and unplugs and plugs back with the daemon running.
- Every user endpoint declares a minimum role, and the unit tests read every
  shipped manifest to assert it.
- No path collides with another plugin's.
- The backend has a test that does not need a controller: stub `shell` and Luna.
- Nothing has a mutable default.
- Every route reads well at `/api/v1/docs`: a description, each path variable explained
  with an example, an example body, an example answer, and the errors its own work gives.
