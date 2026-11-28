from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier

import pytest

from keepygaga import installer, launchers, sync, watcher
from keepygaga.host_common import HostSetupError, HostSetupPartialError
from tests.conftest import config_for


@pytest.fixture
def uv_tool_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    root = tmp_path / "uv" / "tools"
    monkeypatch.setattr(installer, "_uv_tool_root", lambda: root)
    return root


def test_install_channel_uses_the_active_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prefix = tmp_path / "uv" / "tools" / "keepygaga"
    prefix.mkdir(parents=True)
    prefix.joinpath("uv-receipt.toml").write_text(
        '[tool]\nrequirements = [{ name = "keepygaga" }]\n', encoding="utf-8"
    )
    monkeypatch.setattr(installer.sys, "prefix", str(prefix))
    monkeypatch.setattr(installer.sys, "executable", str(prefix / "bin" / "python"))

    assert installer._channel() == "uv-tool"


def test_install_channel_does_not_trust_a_uv_shaped_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    prefix = tmp_path / "uv" / "tools" / "keepygaga"
    monkeypatch.setattr(installer.sys, "prefix", str(prefix))
    monkeypatch.setattr(installer.sys, "executable", str(prefix / "bin" / "python"))

    assert installer._channel() == "python-package"


def test_install_channel_recognizes_pipx_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prefix = "/Users/example/.local/pipx/venvs/keepygaga"
    monkeypatch.setattr(installer.sys, "prefix", prefix)
    monkeypatch.setattr(installer.sys, "executable", f"{prefix}/bin/python")

    assert installer._channel() == "pipx"


def test_active_launcher_stays_with_the_running_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    scripts = tmp_path / ("Scripts" if launchers.os.name == "nt" else "bin")
    scripts.mkdir()
    launcher = scripts / ("keepygaga.exe" if launchers.os.name == "nt" else "keepygaga")
    launcher.write_text("launcher", encoding="utf-8")
    launcher.chmod(0o700)
    monkeypatch.setattr(launchers.sys, "prefix", str(tmp_path))
    monkeypatch.setattr(launchers.shutil, "which", lambda _name: "/wrong/keepygaga")

    assert launchers.resolve_active_launcher("keepygaga") == launcher.resolve()


def test_install_uses_selected_hosts_and_records_observational_state(
    tmp_path: Path, monkeypatch
) -> None:
    config_path = tmp_path / "config.toml"
    memory_root = tmp_path / "agents-memory"
    state = tmp_path / "install-state.json"
    calls: list[str] = []
    monkeypatch.setattr(installer, "state_path", lambda *_args: state)
    monkeypatch.setattr(
        installer,
        "_call_host",
        lambda host, *_args: calls.append(host) or {"status": "no_op"},
    )

    result = installer.install(config_path, memory_root, ["codex", "codex"])

    assert result["status"] == "applied"
    assert calls == ["codex"]
    assert state.exists()
    assert memory_root.joinpath("profile.md").exists()
    generated = config_path.read_text(encoding="utf-8")
    assert "[memory.limits]" in generated
    assert "block_bytes = 8192" in generated
    assert result["sync"]["status"] == "no_op"  # type: ignore[index]
    assert result["watcher"]["status"] in {"applied", "skipped"}  # type: ignore[index]
    assert "stale_hosts" not in result


def test_install_removes_sibling_hooks_and_reports_stale_hosts(
    tmp_path: Path, monkeypatch
) -> None:
    config_path = tmp_path / "config.toml"
    state = tmp_path / "install-state.json"
    state.write_text(
        json.dumps(
            {
                "schema_version": installer.INSTALLER_SCHEMA_VERSION,
                "hosts": {
                    "codex": {"reconciled_version": "0.0.1"},
                    "claude-code": {"reconciled_version": "0.0.1"},
                },
            }
        ),
        encoding="utf-8",
    )
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(installer, "state_path", lambda *_args: state)
    monkeypatch.setattr(
        installer,
        "_call_host",
        lambda host, action, *_args: (
            calls.append((host, action))
            or {"status": "applied" if action == "remove_hooks" else "no_op"}
        ),
    )

    result = installer.install(config_path, tmp_path / "agents-memory", ["codex"])

    assert calls == [("codex", "setup"), ("claude-code", "remove_hooks")]
    assert result["sibling_hooks"] == {"claude-code": {"status": "applied"}}
    assert result["stale_hosts"] == ["claude-code"]
    assert result["next_step"] == "run keepygaga repair --yes to reconcile stale_hosts"


def test_install_is_partial_when_a_sibling_cleanup_fails(tmp_path: Path) -> None:
    from keepygaga.cli import main

    config_path = tmp_path / "config.toml"
    memory = tmp_path / "agents-memory"
    installer.install(config_path, memory, ["hermes"])
    hermes_config = Path.home() / ".hermes" / "config.yaml"
    hermes_config.write_text("hooks: [unclosed\n", encoding="utf-8")

    result = installer.install(config_path, memory, ["claude-code"])

    assert result["sibling_hooks"]["hermes"]["status"] == "failed"  # type: ignore[index]
    assert result["status"] == "partial_commit"
    exit_code = main(
        [
            "--config",
            str(config_path),
            "install",
            "--host",
            "claude-code",
            "--memory-root",
            str(memory),
            "--yes",
        ]
    )
    assert exit_code == 1


def test_install_counts_a_warning_that_wrote_as_a_change(
    tmp_path: Path, monkeypatch
) -> None:
    state = tmp_path / "install-state.json"
    state.write_text(
        json.dumps(
            {
                "schema_version": installer.INSTALLER_SCHEMA_VERSION,
                "hosts": {"claude-code": {"reconciled_version": "0.0.1"}},
            }
        ),
        encoding="utf-8",
    )
    memory = tmp_path / "agents-memory"
    installer.install(tmp_path / "seed.toml", memory, ["hermes"])

    def call(host: str, action: str, *_args: object) -> dict[str, object]:
        if action == "remove_hooks":
            raise HostSetupError("sibling cleanup failed")
        return {"status": "warning", "access": {"status": "warning", "written": True}}

    monkeypatch.setattr(installer, "state_path", lambda *_args: state)
    monkeypatch.setattr(installer, "_call_host", call)

    result = installer.install(tmp_path / "seed.toml", memory, ["codex"])

    assert result["status"] == "partial_commit"


def test_uninstall_preserves_config_and_memory(tmp_path: Path, monkeypatch) -> None:
    config_path = tmp_path / "config.toml"
    memory_root = tmp_path / "agents-memory"
    state = tmp_path / "install-state.json"
    monkeypatch.setattr(installer, "state_path", lambda *_args: state)
    monkeypatch.setattr(
        installer,
        "_call_host",
        lambda *_args: {"status": "applied"},
    )
    installer.install(config_path, memory_root, ["codex"])

    result = installer.uninstall(config_path, ["codex"])

    assert result["status"] == "applied"
    assert config_path.exists()
    assert memory_root.exists()


def test_install_does_not_overwrite_unconfigured_existing_toml(tmp_path: Path) -> None:
    config = tmp_path / "config.toml"
    original = b'[other]\nvalue = "preserve"\n'
    config.write_bytes(original)

    try:
        installer.ensure_config(config, tmp_path / "memory")
    except HostSetupError as exc:
        assert "does not define memory.root" in str(exc)
    else:
        raise AssertionError("expected fail-closed existing-config error")

    assert config.read_bytes() == original


def test_install_records_each_success_before_later_host_failure(
    tmp_path: Path, monkeypatch
) -> None:
    config = tmp_path / "config.toml"
    memory = tmp_path / "memory"

    def host_result(host, *_args):
        if host == "claude-code":
            raise HostSetupError("simulated failure")
        return {"status": "applied"}

    monkeypatch.setattr(installer, "_call_host", host_result)

    try:
        installer.install(config, memory, ["codex", "claude-code"])
    except HostSetupPartialError as exc:
        hosts = exc.components["hosts"]
        assert isinstance(hosts, dict)
        assert "codex" in hosts
    else:
        raise AssertionError("expected later host failure")

    state = installer._load_state(config)
    assert set(state["hosts"]) == {"codex"}


def test_explicit_configs_have_independent_state_paths(tmp_path: Path) -> None:
    first = tmp_path / "one" / "config.toml"
    second = tmp_path / "two" / "config.toml"

    assert installer.state_path(first) != installer.state_path(second)


@pytest.mark.parametrize("hosts", [["codex"], {"unknown": {}}, {"codex": []}])
def test_load_state_rejects_malformed_hosts(tmp_path: Path, hosts: object) -> None:
    config_path = tmp_path / "config.toml"
    installer.state_path(config_path).write_text(
        json.dumps(
            {
                "schema_version": installer.INSTALLER_SCHEMA_VERSION,
                "hosts": hosts,
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(HostSetupError, match="invalid hosts"):
        installer._load_state(config_path)


@pytest.mark.parametrize("generation", [None, ""])
def test_load_state_rejects_invalid_upgrade_generation(
    tmp_path: Path, generation: object
) -> None:
    config_path = tmp_path / "config.toml"
    installer.state_path(config_path).write_text(
        json.dumps(
            {
                "schema_version": installer.INSTALLER_SCHEMA_VERSION,
                "installed_version": "0.8.0",
                "hosts": {},
                "upgrade_generation": generation,
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(HostSetupError, match="install state is invalid"):
        installer._load_state(config_path)


def test_install_does_not_overwrite_a_concurrent_sibling_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = tmp_path / "config.toml"
    memory_root = tmp_path / "memory"
    state = installer.state_path(config_path)
    initial = {
        "schema_version": installer.INSTALLER_SCHEMA_VERSION,
        "install_channel": "python-package",
        "hosts": {},
    }
    state.write_text(json.dumps(initial), encoding="utf-8")

    def record_sibling(*_args):
        concurrent = {**initial, "hosts": {"claude-code": {}}}
        state.write_text(json.dumps(concurrent), encoding="utf-8")
        return {"status": "no_op"}

    monkeypatch.setattr(installer, "_call_host", record_sibling)

    with pytest.raises(HostSetupPartialError, match="state could not be updated"):
        installer.install(config_path, memory_root, ["codex"])

    assert json.loads(state.read_text(encoding="utf-8"))["hosts"] == {"claude-code": {}}


def test_install_restarts_when_upgrade_generation_is_newer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = tmp_path / "config.toml"
    installer.state_path(config_path).write_text(
        json.dumps(
            {
                "schema_version": installer.INSTALLER_SCHEMA_VERSION,
                "installed_version": "0.8.0",
                "install_channel": "uv-tool",
                "hosts": {},
                "upgrade_generation": "generation",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(installer, "_call_host", lambda *_args: {"status": "no_op"})
    monkeypatch.setattr(installer, "__version__", "0.8.1")
    installer.install(config_path, tmp_path / "memory", ["codex"])
    state = installer._load_state(config_path)
    assert state["upgrade_generation"] == "generation"

    monkeypatch.setattr(installer, "__version__", "0.9.0")
    installer.install(config_path, tmp_path / "memory", ["claude-code"])
    state = installer._load_state(config_path)
    assert state["installed_version"] == "0.9.0"
    assert state["upgrade_generation"] == "generation"

    monkeypatch.setattr(installer, "__version__", "0.7.3")
    with pytest.raises(HostSetupError, match="runtime changed"):
        installer.install(config_path, tmp_path / "memory", ["grok"])


def test_state_writers_serialize_the_final_replace(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    ready = Barrier(2)

    def write(host: str) -> str:
        ready.wait()
        try:
            installer._write_state(
                config_path,
                tmp_path / "memory",
                {host: {}},
                expected_original=None,
            )
        except HostSetupError:
            return "conflict"
        return "applied"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(write, ("codex", "claude-code")))

    assert sorted(results) == ["applied", "conflict"]


def test_status_plan_distinguishes_update_from_initialization(
    tmp_path: Path, monkeypatch, uv_tool_root: Path
) -> None:
    monkeypatch.setattr(installer, "_channel", lambda: "uv-tool")
    monkeypatch.setattr(installer, "_install_source", lambda: "release-wheel")
    config_path = tmp_path / "config.toml"

    update = installer.status(
        config_path,
        latest_version="v99.0.0",
        host="codex",
    )
    current = installer.status(
        config_path,
        latest_version=installer.__version__,
        host="codex",
    )

    assert update["lifecycle"]["action"] == "update"  # type: ignore[index]
    assert update["lifecycle"]["tool_root"] == str(uv_tool_root)  # type: ignore[index]
    assert current["lifecycle"]["action"] == "initialize"  # type: ignore[index]


def test_status_plan_distinguishes_activate_repair_and_no_op(
    tmp_path: Path, monkeypatch
) -> None:
    config_path = tmp_path / "config.toml"
    memory_root = tmp_path / "memory"
    monkeypatch.setattr(installer, "_channel", lambda: "uv-tool")
    monkeypatch.setattr(installer, "_install_source", lambda: "release-wheel")
    monkeypatch.setattr(
        installer,
        "_call_host",
        lambda *_args: {"status": "no_op"},
    )
    installer.install(config_path, memory_root, ["codex"])

    monkeypatch.setattr(installer, "_block_status", lambda *_args: "current")
    monkeypatch.setattr(installer, "_wiring_status", lambda *_args: "current")
    activate = installer.status(
        config_path,
        latest_version=installer.__version__,
        host="claude-code",
    )
    no_op = installer.status(
        config_path,
        latest_version=installer.__version__,
        host="codex",
    )
    state = installer._load_state(config_path)
    state["hosts"]["codex"]["contract_version"] = 0
    installer.state_path(config_path).write_text(json.dumps(state), encoding="utf-8")
    stale_projection = installer.status(
        config_path,
        latest_version=installer.__version__,
        host="codex",
    )
    monkeypatch.setattr(installer, "_block_status", lambda *_args: "drift")
    repair = installer.status(
        config_path,
        latest_version=installer.__version__,
        host="codex",
    )

    assert activate["lifecycle"]["action"] == "activate"  # type: ignore[index]
    assert no_op["lifecycle"]["action"] == "no_op"  # type: ignore[index]
    assert stale_projection["lifecycle"]["action"] == "repair"  # type: ignore[index]
    assert repair["lifecycle"]["action"] == "repair"  # type: ignore[index]


def test_status_plan_keeps_unreconciled_sibling_stale(
    tmp_path: Path, monkeypatch
) -> None:
    config_path = tmp_path / "config.toml"
    memory_root = tmp_path / "memory"
    monkeypatch.setattr(installer, "_channel", lambda: "uv-tool")
    monkeypatch.setattr(installer, "_install_source", lambda: "release-wheel")
    monkeypatch.setattr(
        installer,
        "_call_host",
        lambda *_args: {"status": "no_op"},
    )
    monkeypatch.setattr(installer, "__version__", "0.7.3")
    installer.install(config_path, memory_root, ["codex", "claude-code"])

    monkeypatch.setattr(installer, "__version__", "0.8.0")
    installer.install(config_path, memory_root, ["codex"])
    monkeypatch.setattr(installer, "_block_status", lambda *_args: "current")
    monkeypatch.setattr(installer, "_wiring_status", lambda *_args: "current")

    current = installer.status(
        config_path,
        latest_version="0.8.0",
        host="codex",
    )
    sibling = installer.status(
        config_path,
        latest_version="0.8.0",
        host="claude-code",
    )
    state = installer._load_state(config_path)

    assert current["lifecycle"]["action"] == "no_op"  # type: ignore[index]
    assert sibling["lifecycle"]["action"] == "repair"  # type: ignore[index]
    assert state["hosts"]["codex"]["reconciled_version"] == "0.8.0"
    assert state["hosts"]["claude-code"]["reconciled_version"] == "0.7.3"


def test_planned_status_reads_only_the_current_host_contract(
    tmp_path: Path, monkeypatch
) -> None:
    config_path = tmp_path / "config.toml"
    memory_root = tmp_path / "memory"
    monkeypatch.setattr(installer, "_channel", lambda: "uv-tool")
    monkeypatch.setattr(installer, "_install_source", lambda: "release-wheel")
    monkeypatch.setattr(installer, "_call_host", lambda *_args: {"status": "no_op"})
    installer.install(config_path, memory_root, ["codex", "claude-code"])
    checked: list[str] = []
    monkeypatch.setattr(installer, "_wiring_status", lambda *_args: "current")
    monkeypatch.setattr(
        installer,
        "_block_status",
        lambda selected, *_args: checked.append(selected) or "current",
    )

    result = installer.status(
        config_path,
        latest_version=installer.__version__,
        host="codex",
    )

    assert set(result["hosts"]) == {"codex"}  # type: ignore[arg-type]
    assert set(checked) == {"codex"}


@pytest.mark.parametrize("channel", ["python-package", "pipx"])
def test_status_plan_refuses_unknown_update_owner(
    tmp_path: Path, monkeypatch, channel: str
) -> None:
    monkeypatch.setattr(installer, "_channel", lambda: channel)

    result = installer.status(
        tmp_path / "config.toml",
        latest_version="99.0.0",
        host="codex",
    )

    assert result["lifecycle"]["action"] == "manual_review"  # type: ignore[index]


def test_status_plan_never_downgrades_or_switches_a_specific_owner(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(installer, "_channel", lambda: "uv-tool")
    monkeypatch.setattr(installer, "_install_source", lambda: "release-wheel")
    monkeypatch.setattr(installer, "__version__", "1.0.0")
    newer = installer.status(
        tmp_path / "config.toml",
        latest_version="0.9.0",
        host="codex",
    )
    monkeypatch.setattr(
        installer,
        "_load_state",
        lambda _path: {"install_channel": "pipx"},
    )
    mismatch = installer.status(
        tmp_path / "config.toml",
        latest_version="1.0.0",
        host="codex",
    )

    assert newer["lifecycle"]["action"] == "manual_review"  # type: ignore[index]
    assert mismatch["lifecycle"]["action"] == "manual_review"  # type: ignore[index]


@pytest.mark.parametrize("live_channel", ["uv-tool", "python-package"])
def test_status_plan_refuses_generic_channel_even_at_same_version(
    tmp_path: Path, monkeypatch, live_channel: str
) -> None:
    config_path = tmp_path / "config.toml"
    memory_root = tmp_path / "memory"
    monkeypatch.setattr(installer, "_channel", lambda: live_channel)
    monkeypatch.setattr(
        installer,
        "_call_host",
        lambda *_args: {"status": "no_op"},
    )
    installer.install(config_path, memory_root, ["codex"])
    state = installer._load_state(config_path)
    state["install_channel"] = "python-package"
    installer.state_path(config_path).write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(installer, "_block_status", lambda *_args: "current")
    monkeypatch.setattr(installer, "_wiring_status", lambda *_args: "current")

    result = installer.status(
        config_path,
        latest_version=installer.__version__,
        host="codex",
    )

    assert result["install_channel"] == live_channel
    assert result["recorded_install_channel"] == "python-package"
    assert result["lifecycle"]["action"] == "manual_review"  # type: ignore[index]


@pytest.mark.parametrize("recorded", ["mystery", [], {}])
def test_status_plan_refuses_invalid_recorded_owner(
    tmp_path: Path, monkeypatch, recorded: object
) -> None:
    monkeypatch.setattr(installer, "_channel", lambda: "uv-tool")
    monkeypatch.setattr(installer, "_install_source", lambda: "release-wheel")
    monkeypatch.setattr(
        installer,
        "_load_state",
        lambda _path: {"install_channel": recorded},
    )

    result = installer.status(
        tmp_path / "config.toml",
        latest_version="99.0.0",
        host="codex",
    )

    assert result["lifecycle"]["action"] == "manual_review"  # type: ignore[index]


def test_block_status_tracks_rendering_and_conflicts(
    tmp_path: Path, home: Path, memory_root: Path
) -> None:
    config = config_for(memory_root)
    codex_home = home / ".codex"
    codex_home.mkdir()
    assert installer._block_status("codex", config) == "missing"
    sync.write_rules(
        codex_home / "AGENTS.md",
        sync.render_block(config),
        root=memory_root,
        backup=False,
    )
    assert installer._block_status("codex", config) == "current"
    (memory_root / "topics" / "new.md").write_text(
        '---\ndescription: "d"\naliases: []\n---\n', encoding="utf-8"
    )
    assert installer._block_status("codex", config) == "stale"
    (codex_home / "AGENTS.override.md").write_text("override\n", encoding="utf-8")
    assert installer._block_status("codex", config) == "conflict"


@pytest.mark.parametrize("latest_version", [installer.__version__, "99.0.0"])
def test_status_plan_sends_contract_conflict_to_manual_review(
    tmp_path: Path, monkeypatch, latest_version: str
) -> None:
    config_path = tmp_path / "config.toml"
    memory_root = tmp_path / "memory"
    monkeypatch.setattr(installer, "_channel", lambda: "uv-tool")
    monkeypatch.setattr(installer, "_install_source", lambda: "release-wheel")
    monkeypatch.setattr(installer, "_call_host", lambda *_args: {"status": "no_op"})
    installer.install(config_path, memory_root, ["codex"])
    monkeypatch.setattr(installer, "_block_status", lambda *_args: "conflict")

    result = installer.status(
        config_path,
        latest_version=latest_version,
        host="codex",
    )

    assert result["lifecycle"]["action"] == "manual_review"  # type: ignore[index]


def test_status_plan_checks_contract_conflict_before_unrecorded_activation(
    tmp_path: Path, monkeypatch
) -> None:
    config_path = tmp_path / "config.toml"
    memory_root = tmp_path / "memory"
    monkeypatch.setattr(installer, "_channel", lambda: "uv-tool")
    monkeypatch.setattr(installer, "_install_source", lambda: "release-wheel")
    monkeypatch.setattr(installer, "_call_host", lambda *_args: {"status": "no_op"})
    installer.install(config_path, memory_root, ["codex"])
    state = installer._load_state(config_path)
    state["hosts"] = {}
    installer.state_path(config_path).write_text(json.dumps(state), encoding="utf-8")
    monkeypatch.setattr(installer, "_block_status", lambda *_args: "conflict")

    result = installer.status(
        config_path,
        latest_version=installer.__version__,
        host="codex",
    )

    assert result["lifecycle"]["action"] == "manual_review"  # type: ignore[index]


def test_status_plan_rejects_invalid_or_incomplete_request(tmp_path: Path) -> None:
    with pytest.raises(HostSetupError, match="requires --latest-version and --host"):
        installer.status(tmp_path / "config.toml", latest_version="0.7.3")
    with pytest.raises(HostSetupError, match="stable release tag"):
        installer.status(
            tmp_path / "config.toml",
            latest_version="latest",
            host="codex",
        )


def test_memory_init_partial_commit_preserves_evidence(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(
        installer,
        "initialize_memory_tree",
        lambda *_args: {
            "status": "partial_commit",
            "created_pages": ["profile.md"],
        },
    )

    try:
        installer.install(tmp_path / "config.toml", tmp_path / "memory", ["codex"])
    except HostSetupPartialError as exc:
        assert exc.components["memory"] == {
            "status": "partial_commit",
            "created_pages": ["profile.md"],
        }
    else:
        raise AssertionError("expected partial memory evidence")


def test_first_host_failure_reports_created_config_and_memory(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(
        installer,
        "_call_host",
        lambda *_args: (_ for _ in ()).throw(HostSetupError("host preflight failed")),
    )

    try:
        installer.install(tmp_path / "config.toml", tmp_path / "memory", ["codex"])
    except HostSetupPartialError as exc:
        assert exc.components["config"]["status"] == "applied"  # type: ignore[index]
        assert exc.components["memory"]["status"] == "applied"  # type: ignore[index]
    else:
        raise AssertionError("expected partial initialization evidence")


def test_first_host_partial_failure_reports_created_config_and_memory(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(
        installer,
        "_call_host",
        lambda *_args: (_ for _ in ()).throw(
            HostSetupPartialError(
                "host partially applied", {"mcp": {"status": "applied"}}
            )
        ),
    )

    try:
        installer.install(tmp_path / "config.toml", tmp_path / "memory", ["codex"])
    except HostSetupPartialError as exc:
        assert exc.components["config"]["status"] == "applied"  # type: ignore[index]
        assert exc.components["memory"]["status"] == "applied"  # type: ignore[index]
        assert exc.components["hosts"]["codex"]["mcp"] == {  # type: ignore[index]
            "status": "applied"
        }
    else:
        raise AssertionError("expected complete partial evidence")


def test_status_detects_legacy_wiring_and_stale_block_without_writes(
    tmp_path: Path, home: Path, monkeypatch: pytest.MonkeyPatch, uv_tool_root: Path
) -> None:
    monkeypatch.setattr(installer, "_channel", lambda: "uv-tool")
    monkeypatch.setattr(installer, "_install_source", lambda: "release-wheel")
    config_path = tmp_path / "config.toml"
    memory_root = tmp_path / "memory"
    installer.install(config_path, memory_root, ["workbuddy"])
    mcp_path = home / ".workbuddy" / "mcp.json"
    state_path = installer.state_path(config_path)
    original_state = state_path.read_bytes()

    def action() -> object:
        planned = installer.status(
            config_path, latest_version=installer.__version__, host="workbuddy"
        )
        return planned["lifecycle"]["action"]  # type: ignore[index]

    assert action() == "no_op"
    mcp_path.write_text(json.dumps({"mcpServers": {"keepygaga": {}}}), encoding="utf-8")
    assert action() == "repair"
    assert "keepygaga" in mcp_path.read_text(encoding="utf-8")
    mcp_path.write_text("invalid JSON", encoding="utf-8")
    assert action() == "manual_review"
    mcp_path.unlink()
    (memory_root / "topics" / "new.md").write_text(
        '---\ndescription: "d"\naliases: []\n---\n', encoding="utf-8"
    )
    assert action() == "repair"
    assert state_path.read_bytes() == original_state


def test_uninstall_of_last_host_removes_watcher(tmp_path: Path, home: Path) -> None:
    config_path = tmp_path / "config.toml"
    installer.install(config_path, tmp_path / "memory", ["workbuddy", "hermes"])

    partial = installer.uninstall(config_path, ["workbuddy"])
    final = installer.uninstall(config_path, ["hermes"])

    assert partial["watcher"]["status"] == "no_op"  # type: ignore[index]
    expected = "applied" if watcher.supported() else "skipped"
    assert final["watcher"]["status"] == expected  # type: ignore[index]
    assert not watcher.plist_path().exists()


@pytest.mark.parametrize("apply", [False, True])
def test_upgrade_requires_explicit_wheel_replacement(
    tmp_path: Path, apply: bool
) -> None:
    config = tmp_path / "config.toml"
    result = installer.upgrade(config, apply=apply)
    assert result["status"] == "manual_review"
    assert "uv tool install --force" in str(result["message"])
    assert [path.name for path in tmp_path.iterdir()] == ["home"]


@pytest.mark.parametrize(
    ("metadata", "expected"),
    [
        ({"url": "file:///checkout", "dir_info": {"editable": True}}, "editable"),
        ({"url": "file:///checkout", "dir_info": {}}, "source-directory"),
        ({"url": "https://github.com/example/repo", "vcs_info": {}}, "vcs"),
        ({"url": "file:///keepygaga.whl", "archive_info": {}}, "local-archive"),
        (
            {"url": "https://example.com/keepygaga.whl", "archive_info": {}},
            "other-archive",
        ),
        ({}, "unknown"),
        (
            {
                "url": "https://github.com/TimWongUp/keepygaga/releases/download/"
                f"v{installer.__version__}/keepygaga-{installer.__version__}-py3-none-any.whl",
                "archive_info": {},
            },
            "release-wheel",
        ),
    ],
)
def test_runtime_plan_uses_live_source_metadata(
    monkeypatch, metadata, expected
) -> None:
    from types import SimpleNamespace

    monkeypatch.setattr(
        installer,
        "distribution",
        lambda _: SimpleNamespace(read_text=lambda _: json.dumps(metadata)),
    )
    monkeypatch.setattr(installer, "_channel", lambda: "uv-tool")
    for version in (installer.__version__, "99.0.0"):
        base, result = installer._runtime_lifecycle(
            {}, latest_version=version, host="codex"
        )
        assert base["install_source"] == expected
        if expected == "local-archive" and version == installer.__version__:
            assert result is None
        elif expected != "release-wheel":
            assert result is not None and result["action"] == "manual_review"
        elif version == "99.0.0":
            assert result is not None and result["action"] == "update"
        else:
            assert result is None


def test_same_version_local_wheel_can_initialize(tmp_path, monkeypatch, uv_tool_root):
    monkeypatch.setattr(installer, "_channel", lambda: "uv-tool")
    monkeypatch.setattr(installer, "_install_source", lambda: "local-archive")
    result = installer.status(
        tmp_path / "config.toml", latest_version=installer.__version__, host="codex"
    )
    lifecycle = result["lifecycle"]
    assert isinstance(lifecycle, dict)
    assert lifecycle["action"] == "initialize"


def test_configs_in_same_directory_have_independent_state_paths(
    tmp_path: Path,
) -> None:
    first = tmp_path / "a.toml"
    second = tmp_path / "b.toml"

    assert installer.state_path(first) != installer.state_path(second)
    assert installer.state_path(tmp_path / "config.toml") == (
        tmp_path.resolve() / "install-state.json"
    )


def _state_payload(config_path: Path) -> str:
    return json.dumps(
        {
            "schema_version": installer.INSTALLER_SCHEMA_VERSION,
            "config_path": str(config_path.resolve()),
            "hosts": {"codex": {}},
        }
    )


def test_load_state_ignores_state_recorded_for_another_config(
    tmp_path: Path,
) -> None:
    config_path = tmp_path / "config.toml"
    installer.state_path(config_path).write_text(
        _state_payload(tmp_path / "other.toml"), encoding="utf-8"
    )

    assert installer._load_state(config_path) == {}


def test_load_state_reads_matching_legacy_shared_state(tmp_path: Path) -> None:
    config_path = tmp_path / "a.toml"
    legacy = tmp_path / "install-state.json"
    legacy.write_text(_state_payload(config_path), encoding="utf-8")

    assert set(installer._load_state(config_path)["hosts"]) == {"codex"}
    assert installer._load_state(tmp_path / "b.toml") == {}


def test_install_preserves_legacy_state_owned_by_another_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recorded_config = tmp_path / "a.toml"
    config_path = tmp_path / "config.toml"
    memory_root = tmp_path / "memory"
    legacy = tmp_path / "install-state.json"
    original = _state_payload(recorded_config)
    legacy.write_text(original, encoding="utf-8")
    calls: list[str] = []
    monkeypatch.setattr(
        installer,
        "_call_host",
        lambda host, *_args: calls.append(host) or {"status": "applied"},
    )

    with pytest.raises(HostSetupError, match="belongs to another config"):
        installer.install(config_path, memory_root, ["grok"])

    assert calls == []
    assert not config_path.exists()
    assert not memory_root.exists()
    assert legacy.read_text(encoding="utf-8") == original
    assert set(installer._load_state(recorded_config)["hosts"]) == {"codex"}

    # A user-led rename to the absent scoped path preserves the legacy record.
    legacy.rename(installer.state_path(recorded_config))
    installer.install(config_path, memory_root, ["grok"])
    assert set(installer._load_state(recorded_config)["hosts"]) == {"codex"}
    assert set(installer._load_state(config_path)["hosts"]) == {"grok"}


def test_repeated_install_is_no_op_and_keeps_one_watcher(tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    memory_root = tmp_path / "memory"
    first = installer.install(config_path, memory_root, ["hermes"])
    second = installer.install(config_path, memory_root, ["hermes"])

    assert first["status"] == "applied"
    assert second["status"] == "no_op", second
    if watcher.supported():
        plist = watcher.plist_path().read_bytes()
        assert str(memory_root.resolve() / "topics").encode() in plist
        assert b"<integer>300</integer>" in plist


def test_repair_records_a_missing_rules_path(home: Path, tmp_path: Path) -> None:
    config_path = tmp_path / "config.toml"
    installer.install(config_path, tmp_path / "memory", ["hermes"])
    state_path = installer.state_path(config_path)
    state = json.loads(state_path.read_text(encoding="utf-8"))
    del state["hosts"]["hermes"]["rules_path"]
    state_path.write_text(json.dumps(state), encoding="utf-8")

    installer.repair(config_path)

    restored = installer._load_state(config_path)
    assert restored["hosts"]["hermes"]["rules_path"] == str(
        home / ".hermes" / "SOUL.md"
    )


def test_install_keeps_an_existing_rules_path(
    home: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = tmp_path / "config.toml"
    memory = tmp_path / "memory"
    installer.install(config_path, memory, ["claude-code"])
    real = str(home / ".claude" / "CLAUDE.md")
    other = home / "other-claude"
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(other))

    installer.install(config_path, memory, ["claude-code"])

    assert (
        installer._load_state(config_path)["hosts"]["claude-code"]["rules_path"] == real
    )
    assert (other / "CLAUDE.md").is_file()
