---
status: accepted
---

# Keep `FakeRedis` as a minimal stateless stub (defer `fakeredis`)

## Context

`docassemble.webapp.daredis` opens live Redis connections at webapp-import time.
The simulator swaps that module with `FakeRedis` in
`src/docassemble_simulator/_runtime.py` (`r`, `r_user`, and
`get_redis_connection`) so local runs do not require a Redis server.

Interviews that use `DARedis` opportunistically (for example, scanning session
keys with `r.scan(...)` or reading hashes with `r.hgetall(...)` in
workflow-management screens) fail with `AttributeError` when a common read/write
method is missing from `FakeRedis`. That raises two recurring questions:

1. Should `FakeRedis` implement all `redis-py` methods (or a `__getattr__`
   catch-all)?
2. Should `FakeRedis` be replaced with the `fakeredis` package
   (<https://pypi.org/project/fakeredis/>)?

## Decision

- Keep `FakeRedis` as a small, stateless, zero-dependency stand-in that returns
  unambiguous empty-store / no-op values (matching the no-server-store boundary
  in ADR-0009).
- Add individual standard key/hash/set/list/scan methods on demand when real
  interviews need them (such as `scan()` returning `(0, [])` and `hgetall()`
  returning `{}`), rather than hand-stubbing the full ~250+ method `redis-py`
  surface or adding a `__getattr__` catch-all.
- Defer adopting `fakeredis` until interviews actually require stateful
  read-after-write Redis behavior during local simulation.

### Why not stub all `redis-py` methods or use `__getattr__`

- **Surface area**: `redis-py` exposes hundreds of commands across Streams, Geo,
  Pub/Sub, Lua/Eval, Sorted Sets, Transactions, and ACLs with distinct return
  shapes (`int`, `bool`, `None`, `bytes`, `list`, `dict`, `set`, `(cursor,
  items)`). Stubbing all of them creates dead maintenance surface.
- **Silent-stub hazards**: Commands with stateful or blocking contracts
  (`setnx` retry loops, `blpop`, `watch`/`multi`, `pubsub`) can trigger subtle
  downstream bugs or infinite loops when given canned no-op answers, whereas an
  explicit `AttributeError` surfaces the server-store boundary immediately.
- **`__getattr__` obscures failures**: A generic fallback returning `None`
  breaks unpacking/iteration (`cursor, keys = r.scan(...)`) and turns missing
  commands into confusing downstream `TypeError`/`NoneType` errors.

## Reconsidering `fakeredis` later

If interviews later need real in-memory Redis semantics locally (`DARedis`
read-after-write via `set_data`/`get_data`, `hset` -> `hgetall`, `setnx` locks,
or pipeline results), adopting `fakeredis` is preferable to expanding
`FakeRedis` into a partial reimplementation. Modern `fakeredis` supports Python
3.12-3.14 and requires `redis>=4.3` (compatible with `docassemble-webapp`'s
pinned `redis==8.2.0`) plus `sortedcontainers`.

Before switching to `fakeredis`, resolve three design points:

1. **One-shot CLI vs. persistent worker parity (ADR-0017)**:
   `fakeredis.FakeServer()` lives in memory for one process. Without an explicit
   lifecycle boundary, a persistent worker (`SimulatorRunner`) would retain
   Redis state across `start`/`answer` steps — and leak state across interviews
   or sessions — while one-shot CLI invocations (`sim start` -> `sim answer`)
   would lose state between commands. Decide explicitly whether Redis state is
   reset per operation, scoped per session/workspace activation, or persisted
   under `.simulator/`.
2. **Isolation between `daredis.r` and `daredis.r_user`**:
   `docassemble.webapp.daredis` exposes both internal server Redis (`r`) and
   user-facing `DARedis` (`r_user`). Making `r` stateful can change internal
   docassemble cache/lock code paths across repeated calls in a long-lived
   worker. Keep `r` and `r_user` on separate `FakeServer` instances (or keep `r`
   stateless while backing only `r_user` with `fakeredis`) and validate under
   `mise run test:runtime`.
3. **Dependency footprint and version coupling**:
   Core simulator dependencies in `pyproject.toml` are intentionally minimal
   (`esprima2`, `pyyaml`) because the simulator installs into the target
   package's interpreter alongside `docassemble-webapp`'s exact pins. Decide
   whether `fakeredis` belongs in core `dependencies` or as an optional extra /
   opt-in backend.

## Consequences

- `pyproject.toml` stays free of `redis` and `sortedcontainers` in core
  dependencies, avoiding pin coupling with `docassemble-webapp` and keeping fast
  non-runtime environments lean.
- One-shot CLI and persistent worker runs keep identical stateless Redis
  behavior with no cross-interview state leaks.
- Interviews that depend on stateful Redis round-trips remain a documented
  server-store boundary until `fakeredis` is revisited.

## Amendment

Docassemble 1.10.25+ stopped embedding raw restricted action payloads
(`_da_*` and `need`) in rendered action URLs. Instead, `url_action()`,
`url_ask()`, and list table controls call `stash_action()`, which writes the
serialized payload to server Redis (`get_server_redis()` / `daredis.r`) under
`da:action_pre:<code>` and renders a `_da_pre` wrapper URL. Immediately within
the same execution operation, `describe_question_result()` / `screen_actions()`
reads `da:action_pre:<code>` back from `get_server_redis()` and stores the
unwrapped payload in `screen["actions"]` (and `row_actions`) inside the saved
session. Later `action` and `row-action` operations dispatch that persisted
payload directly and never query Redis.

To support docassemble 1.10.25+ without expanding `FakeRedis` into a general
Redis reimplementation or taking on `fakeredis` prematurely, this ADR records
one narrow, operation-scoped exception:

- **Prefix and handle isolation**: Only `da:action_pre:` keys on `daredis.r`
  (`FakeRedis(stash_actions=True)`) store and return bytes on `set`/`get`/
  `delete`. All other keys on `r`, as well as all calls on `daredis.r_user`
  (`DARedis`) and `get_redis_connection()` (`FakeRedis(stash_actions=False)`),
  remain completely stateless no-ops.
- **Operation-scoped lifecycle (ADR-0017 parity)**: `SimulatorRuntime.activate()`
  binds a fresh `da:action_pre:` dict via a `ContextVar` (`_ACTIVE_ACTION_STASH`)
  and discards it on exit. Because stashing and screen-action resolution happen
  within one operation, one-shot CLI runs and persistent worker runs
  (`SimulatorRunner`) observe identical empty-start / empty-end Redis state with
  no cross-operation or cross-session leaks and no eviction cap. As a documented
  boundary, an interview that pre-computes a `url_action()`/`url_ask()` URL in
  one operation, caches the URL string in a saved namespace variable, and
  renders it in a later operation will see that token fail to resolve as
  expired, since no cross-operation Redis store is persisted.
- **Why `fakeredis` remains deferred**: `da:action_pre:` is an internal
  render-time transport handshake rather than general interview Redis state.
  Adopting `fakeredis` to satisfy a mandatory 1.10.25+ code path would make
  `fakeredis`, `redis`, and `sortedcontainers` core dependencies coupled to
  `docassemble-webapp`'s exact `redis` pins (for example, `redis==8.2.0`
  required `fakeredis>=2.41.0`) while still requiring per-operation resets that
  do not persist `DARedis` state across turns. `fakeredis` remains the
  preferred path if interviews later require general stateful Redis semantics
  locally.
