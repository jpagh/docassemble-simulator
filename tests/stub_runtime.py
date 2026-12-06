"""Shared stub-runtime helpers for fast tests (no docassemble required)."""

from __future__ import annotations

import importlib.abc
import sys
import types
from contextlib import contextmanager


def docassemble_package():
    """A bare ``docassemble`` + ``docassemble.base`` package skeleton."""
    da = types.ModuleType("docassemble")
    da.__path__ = []
    base = types.ModuleType("docassemble.base")
    base.__path__ = []
    da.base = base
    return da, base


def purge_docassemble_modules(monkeypatch) -> None:
    """Drop every cached ``docassemble`` module so the next import re-resolves."""
    for name in [
        name
        for name in sys.modules
        if name == "docassemble" or name.startswith("docassemble.")
    ]:
        monkeypatch.delitem(sys.modules, name)


def install_modules(monkeypatch, modules, absent=()):
    """Install stub modules, removing names the test declares absent."""
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    for name in absent:
        monkeypatch.delitem(sys.modules, name, raising=False)


def stub_incomplete_runtime(
    monkeypatch,
    *,
    missing_plugin_manager=False,
    missing_webapp=False,
    missing_thread_context=False,
):
    """Install a modern stub runtime missing selected required modules."""
    da, base = docassemble_package()
    functions = types.ModuleType("docassemble.base.functions")
    config = types.ModuleType("docassemble.base.config")
    config.daconfig = {}
    util = types.ModuleType("docassemble.base.util")
    util.Individual = type("Individual", (), {})
    util.background_action = None
    background = types.ModuleType("docassemble.base.background")
    background.bg_action = None
    pm_module = types.ModuleType("docassemble.base.plugin_manager")
    pm_module.pm = types.SimpleNamespace(get_plugin=lambda name: object())
    webapp = types.ModuleType("docassemble.webapp")
    webapp.__path__ = []
    modules = {
        "docassemble": da,
        "docassemble.base": base,
        "docassemble.base.background": background,
        "docassemble.base.functions": functions,
        "docassemble.base.config": config,
        "docassemble.base.util": util,
        "docassemble.webapp": webapp,
    }
    absent: list[str] = []
    if missing_plugin_manager:
        absent.append("docassemble.base.plugin_manager")
    else:
        modules["docassemble.base.plugin_manager"] = pm_module
    if missing_webapp:
        absent.extend(
            (
                "docassemble.webapp.main",
                "docassemble.webapp.main.hooks",
                "docassemble.webapp.interview",
                "docassemble.webapp.interview.hooks",
            )
        )
    else:
        webapp_main = types.ModuleType("docassemble.webapp.main")
        webapp_main.__path__ = []
        main_hooks = types.ModuleType("docassemble.webapp.main.hooks")
        webapp_main.hooks = main_hooks
        webapp_interview = types.ModuleType("docassemble.webapp.interview")
        webapp_interview.__path__ = []
        interview_hooks = types.ModuleType("docassemble.webapp.interview.hooks")
        webapp_interview.hooks = interview_hooks
        webapp.main = webapp_main
        webapp.interview = webapp_interview
        modules.update(
            {
                "docassemble.webapp.main": webapp_main,
                "docassemble.webapp.main.hooks": main_hooks,
                "docassemble.webapp.interview": webapp_interview,
                "docassemble.webapp.interview.hooks": interview_hooks,
            }
        )
    if missing_thread_context:
        absent.append("docassemble.base.thread_context")
    install_modules(monkeypatch, modules, absent=tuple(absent))
    return functions


@contextmanager
def blocked_docassemble_imports(monkeypatch):
    """Block every ``docassemble`` import, simulating a wrong interpreter."""
    purge_docassemble_modules(monkeypatch)

    class _Blocker(importlib.abc.MetaPathFinder):
        def find_spec(self, fullname, path=None, target=None):
            if fullname == "docassemble" or fullname.startswith("docassemble."):
                raise ModuleNotFoundError(
                    f"No module named {fullname!r}", name=fullname
                )

    blocker = _Blocker()
    sys.meta_path.insert(0, blocker)
    try:
        yield
    finally:
        sys.meta_path.remove(blocker)


def stub_background_modules(monkeypatch, *, this_thread=None):
    """Install modern stub modules for foreground background-action tests."""
    da, base = docassemble_package()
    background = types.ModuleType("docassemble.base.background")
    background.bg_action = None
    functions = types.ModuleType("docassemble.base.functions")
    interview = types.SimpleNamespace(
        askfor=lambda *args, **kwargs: {
            "question": types.SimpleNamespace(
                question_type="backgroundresponse", backgroundresponse=42
            )
        }
    )
    functions.this_thread = (
        this_thread
        if this_thread is not None
        else types.SimpleNamespace(
            current_dict={},
            current_info={},
            interview_status=object(),
            interview=interview,
        )
    )
    config = types.ModuleType("docassemble.base.config")
    config.daconfig = {}
    util = types.ModuleType("docassemble.base.util")
    util.Individual = type("Individual", (), {})
    util.background_action = None
    base.background = background
    base.functions = functions
    base.config = config
    base.util = util
    install_modules(
        monkeypatch,
        {
            "docassemble": da,
            "docassemble.base": base,
            "docassemble.base.background": background,
            "docassemble.base.functions": functions,
            "docassemble.base.config": config,
            "docassemble.base.util": util,
        },
    )
    return background, functions, util
