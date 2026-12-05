---
status: accepted
---

# Drop docassemble 1.9.x and CPython before 3.12

## Context

The simulator has carried two runtime families since the beginning: legacy
docassemble 1.9.x (thread-local server interface) and modern 1.10.x (hook
interface). Each family had a provisioned lane (`.venv-da19` / `.venv-da110`),
its own half of every contract test, and its own documentation row. The 1.9
lane also needed a CPython 3.10 fast lane (`mise run test:py310`) because the
simulator package declared `requires-python >= 3.10`.

Three things changed the cost/benefit:

- **Upstream moved.** `docassemble-base` 1.10.6 and newer require CPython 3.12,
  and 1.10.18 carries security fixes that earlier 1.10.x releases do not. The
  universal lock could not resolve any 1.10 release past 1.10.5 while the
  project still declared 3.10, so the modern lane was silently testing an old
  release. Pinning 1.10.18 required either a version-forked lock or a 3.12
  floor; forking the lock still leaves `numpy==2.2.6`/`scipy==1.15.3` from
  1.9.13 as source builds on CPython 3.14.
- **The alerts were the legacy fork.** Of the 105 open advisories at 26.12.0,
  81 came only from the legacy fork's older pins (Pillow 12.0.0, aiohttp
  3.13.5, soupsieve 2.8.1, pyasn1 0.6.3, and similar). ADR-0015 measured a drop
  of the legacy lane as the only option that cleared a meaningful fraction of
  them.
- **Nobody needs it.** The maintainer's own projects all target 1.10.18 as a
  minimum, so the 1.9 lane has no consumer paying for its upkeep.

## Decision

- `requires-python` becomes `>=3.12`, and the `da110` dependency group requires
  `docassemble-base>=1.10.18,<1.11` and `docassemble-webapp>=1.10.18,<1.11`
  unconditionally. `tomli` leaves the dependency set; `tomllib` is in 3.12.
- The `da19` group, `sync:da19`, `test:py310`, `.venv-da19`, and
  `DASIMULATOR_REAL_PYTHON_19` are removed. The runtime gate provisions one
  lane, exports one interpreter, and requires one family (`modern`).
- A 1.9.x interpreter is rejected rather than silently accepted: the gate
  preflight fails with the provisioning command, and the `real_python` fixture
  fails the session with the drop message.
- 26.12.0 is the boundary release. It is the last wheel whose `Requires-Python`
  admits 3.10/3.11 and the last one that provisions the legacy lane, so `pip`
  on those interpreters keeps selecting it.
- Upstream pins stay untouched. The remaining advisories are upstream's to
  fix; this decision does not license `override-dependencies` on the lane.

Dead 1.9 seam code (`thread_context` fallbacks, legacy `server` bindings, the
1.9 `get_user_dict()` frame scan, legacy `DAFile.initialize()` allocation) is
**not** removed by this decision. It is still covered by stub-based fast tests
and removing it is a separate, reviewable change; until then the simulator
reports the installed pair instead of claiming 1.9 support.

## Considered options

| Option | Consequence |
| --- | --- |
| Keep both lanes | 3.10/3.11 stay supported, but the modern lane is stuck at 1.10.5 under a universal lock, or needs a forked lock that still source-builds numpy/scipy on 3.14. 105 advisories stay, 81 of them legacy-only. |
| Drop only the lane, keep declaring 3.10 | The wheel installs on 3.10 where docassemble 1.10.18 cannot, producing an import/provisioning failure instead of a clear resolution boundary. |
| Keep 1.9 documented but untested | The contract claims a family no gate exercises, which is the false-green failure the runtime gate exists to prevent. |
| **Drop the family and raise the floor (chosen)** | 3.10/3.11 users resolve to 26.12.0; later wheels require 3.12. Alerts fall from 105 to 24 (all `nltk==3.9.2`, pinned by docassemble-base/webapp 1.10.18). |

## Consequences

- The security tab still is not green: `nltk==3.9.2` remains upstream's pin, and
  patched releases (3.9.4, 3.10.4) are newer than it. ADR-0015 continues to
  cover those as accepted risk; its "keep `da19`'s 1.9.13 fixture" clause is
  superseded here.
- The runtime gate runs one lane, so the contract selection is roughly half its
  former size. `mise run test:runtime` provisions `.venv-da110` only, and no
  longer needs Homebrew `openblas` on `PKG_CONFIG_PATH` because 1.10.18 ships
  cp314 numpy/scipy wheels.
- Release validation no longer includes the CPython 3.10 fast lane; 3.12 is the
  floor, so the 3.14 development interpreter exercises the supported range.
- Deleted lanes are a local-cleanup concern only: `.venv-da19` and `.venv-310`
  can be removed by hand; both are already ignored by `.venv-*/`.
- Anyone still on docassemble 1.9.x keeps 26.12.0. That release is fully
  functional and documented; it simply stops receiving updates.
