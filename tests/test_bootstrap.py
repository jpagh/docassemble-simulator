import sys
import types
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from stub_runtime import (
    docassemble_package as _docassemble_package,
)
from stub_runtime import (
    install_modules as _install_modules,
)
from stub_runtime import (
    purge_docassemble_modules,
)
from stub_runtime import (
    stub_background_modules as _stub_background_modules,
)

from docassemble_simulator._artifacts import (
    LocalFileRegistry,
    capture_published_attachments,
)
from docassemble_simulator._runtime import (
    SimulatorRuntime,
    _configured_timezone,
    _SimulatorSavedFile,
    _without_pdf_conversion,
    install_attachment_filename_fallback,
)
from docassemble_simulator.config import deep_merge


def _install_bare_docassemble(monkeypatch):
    """Install only the ``docassemble``/``docassemble.base`` package skeleton.

    Injected submodule finders are only reached when the parent package
    imports; without an installed runtime the import fails at ``docassemble``
    before the finder can report the broken dependency.
    """
    da, base = _docassemble_package()
    _install_modules(monkeypatch, {"docassemble": da, "docassemble.base": base})


class TestRuntimeBindings:
    def test_bindings_expose_file_metadata_defaults_and_workspace_lookup(
        self, monkeypatch, tmp_path
    ):
        from docassemble_simulator import _runtime as runtime_module

        da, base = _docassemble_package()
        config = types.ModuleType("docassemble.base.config")
        config.daconfig = {
            "jinja data": {"category": "Family"},
            "timezone": "America/New_York",
        }
        base.config = config
        _install_modules(
            monkeypatch,
            {
                "docassemble": da,
                "docassemble.base": base,
                "docassemble.base.config": config,
            },
        )
        authored = tmp_path / "docassemble" / "pkg" / "data" / "static"
        authored.mkdir(parents=True)
        (authored / "template.docx").write_bytes(b"docx")

        bindings = runtime_module._SimulatorRuntimeBindings()
        assert bindings.get_ext_and_mimetype("pleading.docx") == (
            "docx",
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        assert bindings.get_default_voice() == ""
        assert bindings.get_default_dialect() == ""
        assert bindings.get_default_language() == "en"
        assert bindings.get_default_locale() == "en_US"
        assert bindings.get_default_timezone() == "America/New_York"
        assert bindings.get_default_country() == "US"
        assert bindings.get_hostname() == "localhost"
        assert bindings.get_debug_status() is True
        assert bindings.get_main_page_parts() == {}
        assert bindings.get_button_class_prefix() == "btn"
        assert bindings.get_configuration()["jinja data"] == {"category": "Family"}

        with runtime_module.SimulatorRuntime().activate(tmp_path):
            found = bindings.file_finder("template.docx", package="docassemble.pkg")
            assert found is not None
            assert found["path"] == str(authored / "template.docx")
            url = bindings.url_finder("template.docx", {"package": "docassemble.pkg"})
            assert url is not None and url.startswith("file://")


class TestDiagnosticLogging:
    def test_suppresses_duplicate_include_and_collected_lazy_seek_logs(
        self, monkeypatch
    ):
        from docassemble_simulator._diagnostics import (
            capture_diagnostics,
            is_duplicate_include_log,
        )
        from docassemble_simulator._runtime import install_diagnostic_logging

        da, base = _docassemble_package()
        da_logger = types.ModuleType("docassemble.base.logger")
        emitted: list[str] = []
        da_logger.the_logmessage = emitted.append

        def set_logmessage(func):
            da_logger.the_logmessage = func

        da_logger.set_logmessage = set_logmessage
        base.logger = da_logger
        _install_modules(
            monkeypatch,
            {
                "docassemble": da,
                "docassemble.base": base,
                "docassemble.base.logger": da_logger,
            },
        )

        assert is_duplicate_include_log(
            "Interview: source docassemble.ALToolbox:translation_strings.yml "
            "has already been included.  Skipping."
        )
        assert is_duplicate_include_log(
            "Interview: source docassemble.pkg:data/questions/shared.yml "
            "has already been included. Skipping."
        )
        assert not is_duplicate_include_log(
            "Interview: error reading YAML file main.yml in the block on line 1"
        )

        install_diagnostic_logging()
        install_diagnostic_logging()  # idempotent

        # Idempotent duplicate-include skips are suppressed even outside capture_diagnostics
        da_logger.the_logmessage(
            "Interview: source docassemble.ALToolbox:translation_strings.yml "
            "has already been included.  Skipping."
        )
        # Lazy-seek logs pass through outside capture_diagnostics, and are suppressed inside
        da_logger.the_logmessage(
            "NameError exception during document assembly: foo is not defined"
        )
        with capture_diagnostics():
            da_logger.the_logmessage(
                "NameError exception during document assembly: bar is not defined"
            )
            da_logger.the_logmessage(
                "Interview: source docassemble.ALToolbox:translation_strings.yml "
                "has already been included.  Skipping."
            )
            da_logger.the_logmessage("Interview: error reading YAML file broken.yml")

        assert emitted == [
            "NameError exception during document assembly: foo is not defined",
            "Interview: error reading YAML file broken.yml",
        ]


class TestRuntimeContext:
    def test_missing_thread_context_reports_unsupported_runtime(self, monkeypatch):
        from docassemble_simulator._runtime import (
            RuntimeCompatibilityError,
            runtime_context,
        )

        purge_docassemble_modules(monkeypatch)
        _install_bare_docassemble(monkeypatch)

        with (
            pytest.raises(
                RuntimeCompatibilityError, match="docassemble.base.thread_context"
            ),
            runtime_context(),
        ):
            pass  # pragma: no cover - rejects before entry

    def test_incomplete_thread_context_names_missing_helper(self, monkeypatch):
        from docassemble_simulator._runtime import (
            RuntimeCompatibilityError,
            runtime_context,
        )

        da, base = _docassemble_package()
        thread_context = types.ModuleType("docassemble.base.thread_context")
        thread_context.global_context = lambda g: None
        base.thread_context = thread_context
        _install_modules(
            monkeypatch,
            {
                "docassemble": da,
                "docassemble.base": base,
                "docassemble.base.thread_context": thread_context,
            },
        )

        with (
            pytest.raises(
                RuntimeCompatibilityError,
                match=r"docassemble\.base\.thread_context\.empty_globals",
            ),
            runtime_context(),
        ):
            pass  # pragma: no cover - rejects before entry


# Runtime-seam error-classification tests below exercise private helpers
# (_is_missing_module, _install_relationship_methods,
# _SimulatorRuntimeBindings) against stub modules.
# Per ADR-0002's adapter carve-out, these are narrowly focused seam tests for
# behavior not reachable through the catalog/execution/render/CLI interfaces
# without a real target runtime; each asserts observable error behavior, never
# private structure.
class TestIncompleteRuntime:
    def test_register_hooks_missing_plugin_manager_is_actionable(self, monkeypatch):
        from docassemble_simulator._runtime import (
            RuntimeCompatibilityError,
            register_hooks,
        )

        purge_docassemble_modules(monkeypatch)
        _install_bare_docassemble(monkeypatch)

        with pytest.raises(
            RuntimeCompatibilityError, match="docassemble.base.plugin_manager"
        ) as caught:
            register_hooks()
        assert "1.10.18+" in str(caught.value)

    def test_register_hooks_missing_util_is_actionable(self, monkeypatch):
        from docassemble_simulator._runtime import (
            RuntimeCompatibilityError,
            register_hooks,
        )

        da, base = _docassemble_package()
        pm_module = types.ModuleType("docassemble.base.plugin_manager")
        pm_module.pm = types.SimpleNamespace(get_plugin=lambda name: object())
        config = types.ModuleType("docassemble.base.config")
        config.daconfig = {}
        _install_modules(
            monkeypatch,
            {
                "docassemble": da,
                "docassemble.base": base,
                "docassemble.base.plugin_manager": pm_module,
                "docassemble.base.config": config,
            },
            absent=("docassemble.base.util",),
        )

        with pytest.raises(RuntimeCompatibilityError, match="util"):
            register_hooks()

    def test_register_hooks_missing_webapp_is_actionable(self, monkeypatch):
        from docassemble_simulator._runtime import (
            RuntimeCompatibilityError,
            register_hooks,
        )

        da, base = _docassemble_package()
        pm_module = types.ModuleType("docassemble.base.plugin_manager")
        pm_module.pm = types.SimpleNamespace(get_plugin=lambda name: object())
        util = types.ModuleType("docassemble.base.util")
        util.Individual = type("Individual", (), {})
        webapp = types.ModuleType("docassemble.webapp")
        webapp.__path__ = []
        _install_modules(
            monkeypatch,
            {
                "docassemble": da,
                "docassemble.base": base,
                "docassemble.base.plugin_manager": pm_module,
                "docassemble.base.util": util,
                "docassemble.webapp": webapp,
            },
            absent=(
                "docassemble.webapp.main",
                "docassemble.webapp.main.hooks",
                "docassemble.webapp.interview",
                "docassemble.webapp.interview.hooks",
            ),
        )

        with pytest.raises(RuntimeCompatibilityError, match="webapp"):
            register_hooks()

    def test_missing_module_probe_distinguishes_expected_from_broken(self):
        from docassemble_simulator._runtime import _is_missing_module

        assert _is_missing_module(
            ModuleNotFoundError("absent", name="docassemble.base"),
            "docassemble",
            "docassemble.base",
        )
        assert not _is_missing_module(
            ModuleNotFoundError("broken", name="docassemble.base.dep"),
            "docassemble.base",
        )
        assert not _is_missing_module(
            ModuleNotFoundError("unnamed"), "docassemble.base"
        )

    def test_configuration_without_config_module_is_actionable(self, monkeypatch):
        from docassemble_simulator._runtime import (
            RuntimeCompatibilityError,
            _SimulatorRuntimeBindings,
        )

        da, base = _docassemble_package()
        _install_modules(
            monkeypatch,
            {"docassemble": da, "docassemble.base": base},
            absent=("docassemble.base.config",),
        )

        with pytest.raises(RuntimeCompatibilityError, match="docassemble.base.config"):
            _SimulatorRuntimeBindings().get_configuration()

    def test_configuration_broken_dep_propagates(self, monkeypatch):
        import importlib.abc

        from docassemble_simulator._runtime import _SimulatorRuntimeBindings

        purge_docassemble_modules(monkeypatch)
        _install_bare_docassemble(monkeypatch)

        class _Broken(importlib.abc.MetaPathFinder):
            def find_spec(self, fullname, path=None, target=None):
                if fullname == "docassemble.base.config":
                    raise ModuleNotFoundError(
                        "broken dep inside config", name="some_internal_dep"
                    )

        sys.meta_path.insert(0, _Broken())
        try:
            with pytest.raises(ModuleNotFoundError, match="broken dep"):
                _SimulatorRuntimeBindings().get_configuration()
        finally:
            sys.meta_path.pop(0)

    def test_relationship_methods_broken_dep_propagates(self, monkeypatch):
        import importlib.abc

        from docassemble_simulator._runtime import _install_relationship_methods

        purge_docassemble_modules(monkeypatch)
        _install_bare_docassemble(monkeypatch)

        class _Broken(importlib.abc.MetaPathFinder):
            def find_spec(self, fullname, path=None, target=None):
                if fullname == "docassemble.base.util":
                    raise ModuleNotFoundError(
                        "broken dep inside util", name="some_internal_dep"
                    )

        sys.meta_path.insert(0, _Broken())
        try:
            with pytest.raises(ModuleNotFoundError, match="broken dep"):
                _install_relationship_methods()
        finally:
            sys.meta_path.pop(0)

    def test_relationship_methods_attribute_error_propagates(self, monkeypatch):
        import importlib.abc

        from docassemble_simulator._runtime import _install_relationship_methods

        purge_docassemble_modules(monkeypatch)
        _install_bare_docassemble(monkeypatch)

        class _Boom(importlib.abc.MetaPathFinder):
            def find_spec(self, fullname, path=None, target=None):
                if fullname == "docassemble.base.util":
                    raise AttributeError("boom inside util")

        sys.meta_path.insert(0, _Boom())
        try:
            with pytest.raises(AttributeError, match="boom"):
                _install_relationship_methods()
        finally:
            sys.meta_path.pop(0)

    def test_background_fallback_missing_background_is_actionable(self, monkeypatch):
        from docassemble_simulator._runtime import (
            RuntimeCompatibilityError,
            _install_background_action_fallback,
        )

        purge_docassemble_modules(monkeypatch)
        _install_bare_docassemble(monkeypatch)

        with pytest.raises(
            RuntimeCompatibilityError, match="docassemble.base.background"
        ):
            _install_background_action_fallback("foreground")

    def test_background_fallback_broken_dep_propagates(self, monkeypatch):
        import importlib.abc

        from docassemble_simulator._runtime import _install_background_action_fallback

        purge_docassemble_modules(monkeypatch)
        _install_bare_docassemble(monkeypatch)

        class _Broken(importlib.abc.MetaPathFinder):
            def find_spec(self, fullname, path=None, target=None):
                if fullname == "docassemble.base.background":
                    raise ModuleNotFoundError(
                        "broken dep inside background", name="some_internal_dep"
                    )

        sys.meta_path.insert(0, _Broken())
        try:
            with pytest.raises(ModuleNotFoundError, match="broken dep"):
                _install_background_action_fallback("foreground")
        finally:
            sys.meta_path.pop(0)

    def test_runtime_context_broken_dep_propagates(self, monkeypatch):
        import importlib.abc

        from docassemble_simulator._runtime import runtime_context

        purge_docassemble_modules(monkeypatch)
        _install_bare_docassemble(monkeypatch)

        class _Broken(importlib.abc.MetaPathFinder):
            def find_spec(self, fullname, path=None, target=None):
                if fullname == "docassemble.base.thread_context":
                    raise ModuleNotFoundError(
                        "broken dep inside thread_context", name="some_internal_dep"
                    )

        sys.meta_path.insert(0, _Broken())
        try:
            with (
                pytest.raises(ModuleNotFoundError, match="broken dep"),
                runtime_context(),
            ):
                pass  # pragma: no cover - detection rejects before entry
        finally:
            sys.meta_path.pop(0)


class TestMissingRuntime:
    @pytest.fixture
    def no_docassemble(self, monkeypatch):
        from stub_runtime import blocked_docassemble_imports

        with blocked_docassemble_imports(monkeypatch):
            yield

    def test_runtime_context_reports_missing_runtime(self, no_docassemble):
        from docassemble_simulator._runtime import (
            RuntimeCompatibilityError,
            runtime_context,
        )

        with (
            pytest.raises(RuntimeCompatibilityError, match="No docassemble runtime"),
            runtime_context(),
        ):
            pass  # pragma: no cover - detection rejects before entry

    def test_register_hooks_reports_missing_runtime(self, no_docassemble):
        from docassemble_simulator._runtime import (
            RuntimeCompatibilityError,
            register_hooks,
        )

        with pytest.raises(
            RuntimeCompatibilityError, match="target package interpreter"
        ):
            register_hooks()


class TestBootstrapConfig:
    def test_configured_timezone_uses_docassemble_config(self, monkeypatch):
        da = types.ModuleType("docassemble")
        base = types.ModuleType("docassemble.base")
        config = types.ModuleType("docassemble.base.config")
        config.daconfig = {"timezone": "America/Chicago"}
        base.__path__ = []
        da.base = base
        base.config = config
        for name, module in {
            "docassemble": da,
            "docassemble.base": base,
            "docassemble.base.config": config,
        }.items():
            monkeypatch.setitem(sys.modules, name, module)

        assert _configured_timezone() == "America/Chicago"

    def test_build_status_populates_authenticated_user_profile_fields(
        self, monkeypatch
    ):
        from docassemble_simulator.execution import _build_status

        da, base = _docassemble_package()
        config = types.ModuleType("docassemble.base.config")
        config.daconfig = {
            "timezone": "America/Chicago",
            "country": "CA",
            "language": "fr",
        }
        parse = types.ModuleType("docassemble.base.parse")

        class _StubInterviewStatus:
            def __init__(self, current_info=None):
                self.current_info = current_info

        parse.InterviewStatus = _StubInterviewStatus
        base.config = config
        base.parse = parse
        _install_modules(
            monkeypatch,
            {
                "docassemble": da,
                "docassemble.base": base,
                "docassemble.base.config": config,
                "docassemble.base.parse": parse,
            },
        )

        status = _build_status()
        user = status.current_info["user"]
        assert user["is_authenticated"] is True
        assert user["is_anonymous"] is False
        assert user["email"] == "agent@localhost"
        assert user["firstname"] == "Agent"
        assert user["lastname"] == ""
        assert user["nickname"] == "agent"
        assert user["login_method"] == "local"
        assert user["country"] == "CA"
        assert user["subdivisionfirst"] is None
        assert user["subdivisionsecond"] is None
        assert user["subdivisionthird"] is None
        assert user["organization"] is None
        assert user["language"] == "fr"
        assert user["timezone"] == "America/Chicago"
        assert user["location"] is None

    def test_fake_redis_scan_and_hgetall_return_empty_redis_responses(self):
        from docassemble_simulator._runtime import FakeRedis

        redis = FakeRedis()
        assert redis.scan(cursor=0, match="session:*", count=100) == (0, [])
        assert redis.scan() == (0, [])
        assert redis.hgetall("session:missing") == {}

    def test_fake_redis_stashes_only_action_pre_keys_as_bytes(self, tmp_path):
        from docassemble_simulator._runtime import FakeRedis

        redis = FakeRedis()
        # Outside an active operation, FakeRedis is strictly stateless.
        assert redis.set("da:action_pre:outside", '{"action":"mark","arguments":{}}')
        assert redis.get("da:action_pre:outside") is None

        with SimulatorRuntime().activate(tmp_path):
            assert redis.set(
                name="da:action_pre:tok1",
                value='{"action":"mark","arguments":{}}',
                ex=60,
            )
            assert (
                redis.get(name="da:action_pre:tok1")
                == b'{"action":"mark","arguments":{}}'
            )
            assert redis.delete("da:action_pre:tok1")
            assert redis.get("da:action_pre:tok1") is None

            # Non-action keys stay stateless no-ops so unrelated server hooks do not leak state.
            assert redis.set("da:other:key", "value")
            assert redis.get("da:other:key") is None

    def test_action_pre_stash_is_scoped_to_activation_and_isolated_from_r_user(
        self, monkeypatch, tmp_path
    ):
        from docassemble_simulator._runtime import install_fake_redis

        # Record cleanup in monkeypatch so install_fake_redis never leaks into sys.modules.
        monkeypatch.setitem(sys.modules, "docassemble.webapp.daredis", object())
        install_fake_redis()
        daredis = sys.modules["docassemble.webapp.daredis"]

        # Outside activation, even daredis.r stays stateless.
        assert daredis.r.set("da:action_pre:outside", "outside-val")
        assert daredis.r.get("da:action_pre:outside") is None

        with SimulatorRuntime().activate(tmp_path):
            assert daredis.r.set("da:action_pre:outer", "outer-val")
            assert daredis.r.get("da:action_pre:outer") == b"outer-val"
            # User-facing DARedis and ad-hoc connections remain completely stateless.
            assert daredis.r_user.set("da:action_pre:user", "user-val")
            assert daredis.r_user.get("da:action_pre:user") is None
            assert daredis.r_user.get("da:action_pre:outer") is None
            conn = daredis.get_redis_connection()
            assert conn.set("da:action_pre:conn", "conn-val")
            assert conn.get("da:action_pre:conn") is None

            with SimulatorRuntime().activate(tmp_path / "nested"):
                assert daredis.r.get("da:action_pre:outer") is None
                assert daredis.r.set("da:action_pre:inner", "inner-val")
                assert daredis.r.get("da:action_pre:inner") == b"inner-val"

            assert daredis.r.get("da:action_pre:inner") is None
            assert daredis.r.get("da:action_pre:outer") == b"outer-val"

        # A subsequent operation starts with an empty stash (CLI vs. worker parity).
        with SimulatorRuntime().activate(tmp_path):
            assert daredis.r.get("da:action_pre:outer") is None

    def test_default_config_text_matches_docassemble_defaults(self):
        import yaml

        from docassemble_simulator._runtime import DEFAULT_CONFIG_TEXT
        from docassemble_simulator.config import DOCASSEMBLE_DEFAULTS

        assert yaml.safe_load(DEFAULT_CONFIG_TEXT) == DOCASSEMBLE_DEFAULTS

    def test_prepare_environment_writes_effective_yaml(self, tmp_path, monkeypatch):
        target = tmp_path / ".simulator" / "config-effective.yml"
        with SimulatorRuntime().activate(
            tmp_path,
            config_path=target,
            extra_config={
                "timezone": "America/Chicago",
                "jinja data": {"category": {"family": "Family"}},
            },
        ):
            import yaml

            loaded = yaml.safe_load(target.read_text(encoding="utf-8"))
        assert loaded["timezone"] == "America/Chicago"
        assert loaded["jinja data"]["category"]["family"] == "Family"
        # No server database is substituted; AssemblyLine's PostgreSQL-only
        # session metadata write is off unless the project opts in.
        assert "db" not in loaded
        assert loaded["assembly line"]["update session metadata"] is False

    def test_project_config_can_opt_into_assemblyline_session_metadata(
        self, tmp_path, monkeypatch
    ):
        target = tmp_path / ".simulator" / "config-effective.yml"
        with SimulatorRuntime().activate(
            tmp_path,
            config_path=target,
            extra_config={"assembly line": {"update session metadata": True}},
        ):
            import yaml

            loaded = yaml.safe_load(target.read_text(encoding="utf-8"))
        assert loaded["assembly line"]["update session metadata"] is True


class TestLocalAttachments:
    def test_registry_reserve_and_saved_file_materialize_local_path(self, tmp_path):
        with SimulatorRuntime().activate(tmp_path):
            registry = LocalFileRegistry(tmp_path / ".simulator" / "files")
            number, path = registry.reserve("Merged Bundle.docx")

            assert number == 1
            assert not Path(path).exists()
            metadata = registry.find(number)
            assert metadata["fullpath"] == path
            assert metadata["filename"] == "Merged Bundle.docx"
            assert metadata["extension"] == "docx"

            _SimulatorSavedFile(number, extension="docx").save()
            assert Path(path).is_file()
            assert registry.find(number)["fullpath"] == path

            _SimulatorSavedFile(number).delete()
            assert not Path(path).exists()
            assert registry.find(number) is None

    def test_registry_reserve_preserves_zip_extension(self, tmp_path):
        registry = LocalFileRegistry(tmp_path / ".simulator" / "files")
        number, path = registry.reserve("bundle.zip")

        assert path.endswith(f"dasimulator-{number}.zip")
        assert registry.find(number)["extension"] == "zip"
        assert registry.find(number)["mimetype"] == "application/zip"

    def test_registry_survives_process_shaped_reconstruction_and_publishes_uri(
        self, tmp_path
    ):
        source = tmp_path / "rendered.docx"
        source.write_bytes(b"docx")
        first = LocalFileRegistry(tmp_path / ".simulator" / "files")

        number, extension, mimetype = first.save("Family Plan.docx", source)
        second = LocalFileRegistry(tmp_path / ".simulator" / "files")
        with capture_published_attachments() as published:
            uri = second.url_for(types.SimpleNamespace(number=number))
            uri_again = second.url_for(types.SimpleNamespace(number=number))

        found = second.find(number)
        assert extension == "docx"
        assert mimetype == (
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        )
        assert found["filename"] == "Family Plan.docx"
        assert Path(found["path"]).read_bytes() == b"docx"
        assert uri == Path(found["path"]).resolve().as_uri()
        assert uri_again == uri
        assert len(published) == 1
        assert published[0].filename == "Family Plan.docx"
        assert published[0].uri == uri
        assert published[0].structure == "ok"

    def test_registry_adopts_existing_pre_index_numbered_files(self, tmp_path):
        directory = tmp_path / ".simulator" / "files"
        directory.mkdir(parents=True)
        existing = directory / "dasimulator-22.docx"
        existing.write_bytes(b"old")
        source = tmp_path / "new.docx"
        source.write_bytes(b"new")
        registry = LocalFileRegistry(directory)

        found = registry.find(22, "Family Plan.docx")
        number, _, _ = registry.save("Next Plan.docx", source)

        assert found["filename"] == "Family Plan.docx"
        assert Path(found["path"]) == existing
        assert number == 23
        assert existing.read_bytes() == b"old"

    def test_corrupt_registry_never_reuses_a_number_or_replaces_a_file(self, tmp_path):
        directory = tmp_path / ".simulator" / "files"
        directory.mkdir(parents=True)
        existing = directory / "dasimulator-1.docx"
        existing.write_bytes(b"keep")
        (directory / "index.json").write_text("not json", encoding="utf-8")
        source = tmp_path / "new.docx"
        source.write_bytes(b"replace")

        with pytest.raises(RuntimeError, match="file index"):
            LocalFileRegistry(directory).save("new.docx", source)

        assert existing.read_bytes() == b"keep"

    def test_published_docx_reports_nested_paragraph_structure(self, tmp_path):
        source = tmp_path / "nested.docx"
        with ZipFile(source, "w", ZIP_DEFLATED) as archive:
            archive.writestr(
                "word/document.xml",
                """<?xml version="1.0" encoding="UTF-8"?>
                <w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
                  <w:body><w:p><w:r><w:p><w:r/></w:p></w:r></w:p></w:body>
                </w:document>""",
            )
        registry = LocalFileRegistry(tmp_path / ".simulator" / "files")
        number, _, _ = registry.save("nested.docx", source)

        with capture_published_attachments() as published:
            registry.url_for(types.SimpleNamespace(number=number))

        assert len(published) == 1
        assert published[0].diagnostics[0].kind == "docx-structure"
        assert published[0].diagnostics[0].details == {
            "part": "word/document.xml",
            "problem": "nested-paragraph",
            "count": 1,
        }


class TestAttachmentFormats:
    def test_pdf_conversion_is_omitted_but_docx_remains(self):
        result = {
            "formats_to_use": ["pdf", "docx"],
            "valid_formats": ["pdf", "docx"],
        }

        _without_pdf_conversion(result)

        assert result == {
            "formats_to_use": ["docx"],
            "valid_formats": ["docx"],
        }

    def test_pdf_only_attachment_has_no_output_format(self):
        result = {"formats_to_use": ["pdf"], "valid_formats": ["pdf"]}

        _without_pdf_conversion(result)

        assert result["formats_to_use"] == []
        assert result["valid_formats"] == []

    def test_finalizer_never_receives_generated_pdf(self, monkeypatch):
        seen = {}

        class FakeQuestion:
            def finalize_attachment(self, _attachment, result, _user_dict):
                seen.update(result)
                return result

        parse = types.ModuleType("docassemble.base.parse")
        parse.Question = FakeQuestion
        monkeypatch.setitem(sys.modules, "docassemble.base.parse", parse)
        install_attachment_filename_fallback()
        result = {"formats_to_use": ["pdf", "docx"], "valid_formats": ["pdf", "docx"]}
        FakeQuestion().finalize_attachment(None, result, {})

        assert seen["formats_to_use"] == ["docx"]
        assert seen["valid_formats"] == ["docx"]

    def test_pdf_only_attachment_raises_unavailable(self, monkeypatch):
        """PDF-only finalization raises per ADR-0006 (superseding ADR-0001)."""
        from docassemble_simulator._runtime import PDFConversionUnavailable

        class FakeQuestion:
            def finalize_attachment(self, _attachment, result, _user_dict):
                return result  # pragma: no cover - wrapper raises first

        parse = types.ModuleType("docassemble.base.parse")
        parse.Question = FakeQuestion
        monkeypatch.setitem(sys.modules, "docassemble.base.parse", parse)
        install_attachment_filename_fallback()
        result = {"formats_to_use": ["pdf"], "valid_formats": ["pdf"]}

        with pytest.raises(PDFConversionUnavailable, match="PDF output"):
            FakeQuestion().finalize_attachment(None, result, {})


class TestForegroundBackgroundActions:
    """Foreground background-action behavior via the patched dispatch seam.

    Tests enter through ``_install_background_action_fallback`` — a narrowly
    focused adapter seam under ADR-0002 (no public operation installs
    background dispatch without a real runtime) — and dispatch through the
    1.10 seams (``functions.background_action``, ``util.background_action``,
    ``background.bg_action``), asserting task values only.
    """

    def test_foreground_task_runs_event_in_current_context(self, monkeypatch, tmp_path):
        from docassemble_simulator import _runtime as runtime_module

        thread = types.SimpleNamespace(
            current_dict={"value": 3},
            current_info={},
            interview_status=object(),
            interview=types.SimpleNamespace(
                askfor=lambda *args, **kwargs: {
                    "question": types.SimpleNamespace(
                        question_type="backgroundresponse", backgroundresponse=7
                    )
                }
            ),
        )
        background, functions, util = _stub_background_modules(
            monkeypatch, this_thread=thread
        )
        with runtime_module.SimulatorRuntime().activate(
            tmp_path, background_action_mode="foreground"
        ):
            runtime_module._install_background_action_fallback("foreground")
            for dispatch in (
                functions.background_action,
                util.background_action,
                background.bg_action,
            ):
                task = dispatch("event", answer=1)
                assert task.ready() and not task.failed()
                assert task.get() == 7

        assert thread.current_info == {}

    def test_foreground_action_names_a_reentrant_question(self, monkeypatch, tmp_path):
        """A non-response result names the screen the action re-entered (#56)."""
        from docassemble_simulator import _runtime as runtime_module

        thread = types.SimpleNamespace(
            current_dict={},
            current_info={},
            interview_status=object(),
            interview=types.SimpleNamespace(
                askfor=lambda *args, **kwargs: {
                    "question": types.SimpleNamespace(
                        question_type="fields", name="structured review"
                    ),
                    "sought": "x.poa_general_authorities['real_property']",
                    "question_text": "Which general authorities should Alice grant?",
                }
            ),
        )
        _, functions, _ = _stub_background_modules(monkeypatch, this_thread=thread)
        with runtime_module.SimulatorRuntime().activate(
            tmp_path, background_action_mode="foreground"
        ):
            runtime_module._install_background_action_fallback("foreground")
            task = functions.background_action("al_user_bundle.create_downloads")

        assert task.failed()
        with pytest.raises(RuntimeError) as error:
            task.get()
        message = str(error.value)
        assert "al_user_bundle.create_downloads" in message
        assert "fields" in message
        assert "structured review" in message
        assert "x.poa_general_authorities['real_property']" in message
        assert "Which general authorities should Alice grant?" in message

    def test_foreground_action_without_a_question_keeps_the_boundary(
        self, monkeypatch, tmp_path
    ):
        """No usable result still reports the worker-only boundary (#56)."""
        from docassemble_simulator import _runtime as runtime_module

        thread = types.SimpleNamespace(
            current_dict={},
            current_info={},
            interview_status=object(),
            interview=types.SimpleNamespace(askfor=lambda *args, **kwargs: {}),
        )
        _, functions, _ = _stub_background_modules(monkeypatch, this_thread=thread)
        with runtime_module.SimulatorRuntime().activate(
            tmp_path, background_action_mode="foreground"
        ):
            runtime_module._install_background_action_fallback("foreground")
            task = functions.background_action("event")

        assert task.failed()
        with pytest.raises(RuntimeError) as error:
            task.get()
        assert "worker-only behavior" in str(error.value)

    def test_callable_background_response_becomes_completed_task(
        self, monkeypatch, tmp_path
    ):
        from docassemble_simulator import _runtime as runtime_module

        class BackgroundResponseError(Exception):
            def __init__(self, value):
                self.backgroundresponse = value

        thread = types.SimpleNamespace(
            current_dict={},
            current_info={},
            interview_status=object(),
            interview=object(),
        )
        _, functions, _ = _stub_background_modules(monkeypatch, this_thread=thread)
        errors = types.ModuleType("docassemble.base.error")
        errors.BackgroundResponseError = BackgroundResponseError
        errors.BackgroundResponseActionError = type(
            "BackgroundResponseActionError", (Exception,), {}
        )
        monkeypatch.setitem(sys.modules, "docassemble.base.error", errors)

        def action():
            raise BackgroundResponseError("done")

        with runtime_module.SimulatorRuntime().activate(
            tmp_path, background_action_mode="foreground"
        ):
            runtime_module._install_background_action_fallback("foreground")
            task = functions.background_action(action)

        assert task.ready() and not task.failed()
        assert task.get() == "done"
        assert thread.current_info == {}

    def test_foreground_task_restores_generic_placeholders(self, monkeypatch, tmp_path):
        """Nested attachment questions must not rebind the caller's ``x``."""
        from docassemble_simulator import _runtime as runtime_module

        outer_bundle = types.SimpleNamespace(instanceName="al_user_bundle")
        attachment_object = types.SimpleNamespace(instanceName="client")

        def clobbering_askfor(*args, **kwargs):
            thread.current_dict["x"] = attachment_object
            thread.current_dict["i"] = 7
            return {
                "question": types.SimpleNamespace(
                    question_type="backgroundresponse", backgroundresponse="ok"
                )
            }

        thread = types.SimpleNamespace(
            current_dict={"x": outer_bundle, "value": 1},
            current_info={},
            interview_status=object(),
            interview=types.SimpleNamespace(askfor=clobbering_askfor),
        )
        _, functions, _ = _stub_background_modules(monkeypatch, this_thread=thread)
        with runtime_module.SimulatorRuntime().activate(
            tmp_path, background_action_mode="foreground"
        ):
            runtime_module._install_background_action_fallback("foreground")
            task = functions.background_action("event")

        assert task.get() == "ok"
        assert thread.current_dict["x"] is outer_bundle
        assert "i" not in thread.current_dict

    def test_disabled_mode_retains_pending_task(self, monkeypatch, tmp_path):
        from docassemble_simulator import _runtime as runtime_module

        _, functions, _ = _stub_background_modules(monkeypatch)

        with runtime_module.SimulatorRuntime().activate(
            tmp_path, background_action_mode="disabled"
        ):
            runtime_module._install_background_action_fallback("disabled")
            task = functions.background_action("event")
        assert not task.ready()
        assert not task.failed()


class TestDeepMerge:
    def test_nested_merge_preserves_unrelated_keys(self):
        base = {"a": {"x": 1, "y": 2}, "keep": True}
        deep_merge(base, {"a": {"y": 3}})
        assert base == {"a": {"x": 1, "y": 3}, "keep": True}

    def test_scalar_override_replaces_dict(self):
        base = {"a": {"x": 1}}
        deep_merge(base, {"a": "flat"})
        assert base == {"a": "flat"}

    def test_dict_override_replaces_scalar(self):
        base = {"a": "flat"}
        deep_merge(base, {"a": {"x": 1}})
        assert base == {"a": {"x": 1}}

    def test_new_key_added(self):
        base = {}
        deep_merge(base, {"redis": "redis://localhost:6399"})
        assert base == {"redis": "redis://localhost:6399"}

    def test_deeply_nested(self):
        base = {"a": {"b": {"c": 1, "d": 2}}}
        deep_merge(base, {"a": {"b": {"d": 9}}})
        assert base == {"a": {"b": {"c": 1, "d": 9}}}
