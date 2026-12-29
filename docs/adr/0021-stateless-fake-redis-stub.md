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
