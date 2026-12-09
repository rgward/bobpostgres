import ast
import base64
import contextlib
import json
import sys
import threading
import types
from unittest.mock import MagicMock
import zlib

import pytest

from app import pgbench
from app.environment import ENVIRONMENTS
from tools import non_app_benchmark as controller, non_app_worker as worker


def test_direct_command_is_exact_five_video_flags_not_application_flags():
    assert worker.command("/native/pgbench", 64, 64, 300) == [
        "/native/pgbench", "-c64", "-j64", "-T300", "-P15", "--no-vacuum"]
    assert worker.command("/native/pgbench", 128, 64, 300)[1] == "-c128"


def test_direct_two_second_progress_changes_only_reporting_flag():
    assert worker.command("/native/pgbench", 64, 64, 300, progress=2) == [
        "/native/pgbench", "-c64", "-j64", "-T300", "-P2", "--no-vacuum"]


@pytest.mark.parametrize("progress", [0, -1, 601, True, 2.5, "2", None])
def test_invalid_progress_is_rejected(progress):
    with pytest.raises(ValueError, match="progress"):
        worker.command("pgbench", 64, 64, 300, progress)


def test_cli_passes_progress_to_both_worker_requests(monkeypatch):
    monkeypatch.setenv("BANK_ENVIRONMENT", "koreacentral")
    monkeypatch.setenv("COMPARISON_TOPOLOGY", "multi-zone-ha")
    monkeypatch.setattr(sys, "argv", ["non-app", "check", "--environment", "koreacentral",
                                    "--progress", "2"])
    monkeypatch.setattr(controller.japan, "operator", lambda *args: None)
    monkeypatch.setattr(controller, "AzureCliCredential", MagicMock())
    monkeypatch.setattr(controller, "BlobServiceClient", MagicMock())
    monkeypatch.setattr(controller, "ensure_idle", lambda _: None)
    monkeypatch.setattr(controller, "validate_checks", lambda _: None)
    paired = MagicMock(return_value={})
    monkeypatch.setattr(controller, "paired", paired)
    controller.main()
    request = paired.call_args.args[1]
    assert request["progress"] == 2
    assert request["clients"] == request["threads"] == 64
    assert request["duration"] == 300


@pytest.mark.parametrize("clients,jobs,duration", [
    (129, 64, 300), (64, 65, 300), (63, 32, 300), (64, 64, 0),
    (True, 1, 300), (64, 64, 601),
])
def test_direct_invalid_settings_never_reach_native(clients, jobs, duration):
    with pytest.raises(ValueError):
        worker.command("pgbench", clients, jobs, duration)


def test_headroom_measures_exact_clients_plus_eight_not_a_proxy():
    connection = MagicMock()
    connection.execute.return_value.fetchone.return_value = (180, 3, 0, 41)
    assert worker.headroom(connection, 128)["available"] == 136
    connection.execute.return_value.fetchone.return_value = (180, 3, 0, 42)
    with pytest.raises(RuntimeError, match="headroom"):
        worker.headroom(connection, 128)


@pytest.mark.parametrize("value", [
    None, {"id": "other", "heartbeat": 1000},
    {"id": "owned", "heartbeat": 1000, "cancel": True},
    {"id": "owned", "heartbeat": 979},
    {"id": "owned", "heartbeat": 1060},
])
def test_direct_watchdog_refuses_wrong_cancelled_or_stale_ownership(value, monkeypatch):
    monkeypatch.setattr(worker.time, "time", lambda: 1000)
    with pytest.raises(RuntimeError):
        worker.control_ok(value, "owned")


def test_direct_native_transport_has_no_pgoptions_or_inherited_pg_settings(monkeypatch):
    @contextlib.contextmanager
    def environment(info):
        yield {}
    monkeypatch.setattr(pgbench, "private_environment", environment)
    code, text, expired = pgbench.native_process(
        {"password": "test-only"}, [sys.executable, "-c", "import os; print('PGOPTIONS' in os.environ)"],
        threading.Event(), 10, lambda line: None, options=None)
    assert code == 0 and not expired and text.strip() == "False"


@pytest.mark.parametrize("operation", ["run", "cancel"])
def test_direct_mutations_require_fresh_approval_and_exact_scope_before_azure(monkeypatch, operation):
    monkeypatch.setattr(sys, "argv", ["non-app", operation, "--environment", "koreacentral",
                                    "--run-id", "8f6781ca-c0cc-4b8d-ac31-53a1ba3f3add"])
    operator = MagicMock()
    monkeypatch.setattr(controller.japan, "operator", operator)
    with pytest.raises(ValueError, match="confirmation"):
        controller.main()
    operator.assert_not_called()


def test_direct_inventory_requires_ready_data_and_versions(store):
    values = {target: {"phase": "checked", "inventory": store.read(f"health/{target}.json")}
              for target in controller.TARGETS}
    with pytest.raises(RuntimeError, match="17.11"):
        controller.validate_checks(values)
    for value in values.values():
        value["inventory"].update(server_version_num=170011, pgbench_version="pgbench (PostgreSQL) 17.11")
    controller.validate_checks(values)
    values["horizon"]["inventory"]["dataset_rows"] = 0
    with pytest.raises(RuntimeError, match="blocked"):
        controller.validate_checks(values)


def test_direct_transport_is_explicitly_scoped_and_removes_temporary_script(monkeypatch, tmp_path):
    (tmp_path / "tools").mkdir()
    (tmp_path / "dist").mkdir()
    (tmp_path / "tools/non_app_worker.py").write_text("def main(request): return {'phase':'checked'}")
    monkeypatch.setattr(controller, "ROOT", tmp_path)
    calls = []

    def cli(args):
        calls.append(args)
        script = next((tmp_path / "dist").iterdir()).read_text()
        ast.parse(script.split("<<'DIRECT_TEST'\n", 1)[1].rsplit("\nDIRECT_TEST", 1)[0])
        assert "/api/runs" not in script
        payload = base64.b64encode(zlib.compress(json.dumps({"phase": "checked"}).encode())).decode()
        return {"value": [{"message": "NON_APP_ZJSON=" + payload}]}

    monkeypatch.setattr(controller.japan, "cli", cli)
    result = controller.invoke(ENVIRONMENTS["koreacentral"], "horizon",
                               {"id": "owned", "operation": "check"})
    assert result == {"phase": "checked"}
    assert calls[0][calls[0].index("-g") + 1] == "caldovabank-krc-rg"
    assert not list((tmp_path / "dist").iterdir())


@pytest.mark.parametrize("terminal", [True, False])
def test_original_exclusions_release_only_after_both_persisted_terminal_proofs(
        monkeypatch, tmp_path, terminal):
    (tmp_path / ".azure").mkdir()
    (tmp_path / "dist").mkdir()
    monkeypatch.setattr(controller, "ROOT", tmp_path)
    values = {}
    monkeypatch.setattr(controller, "read", lambda _, name: values.get(name))
    monkeypatch.setattr(controller, "write", lambda _, name, value: values.update({name: dict(value)}))
    monkeypatch.setattr(controller, "ensure_idle", lambda _: None)
    monkeypatch.setattr(controller, "validate_checks", lambda _: None)
    leases = []

    def lease_factory(blob):
        lease = MagicMock()
        lease.id = f"owned-{len(leases)}"
        leases.append(lease)
        return lease

    monkeypatch.setattr(controller, "BlobLeaseClient", lease_factory)
    container = MagicMock()
    container.get_blob_client.return_value.get_blob_properties.return_value.lease.status = "unlocked"

    def invoke(scope, target, request):
        result = {"phase": "completed", "verified": True, "native_exited": True,
                  "terminal": terminal if target == "horizon" else True,
                  "launch_at": 100, "post": {}}
        values[f"direct-tests/{request['id']}/{target}-result.json"] = result
        return {"phase": "completed"}

    class Executor:
        def __init__(self, **kwargs):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def submit(self, function, *args):
            value = function(*args)
            return types.SimpleNamespace(done=lambda: True, result=lambda: value)

    monkeypatch.setattr(controller, "invoke", invoke)
    monkeypatch.setattr(controller, "ThreadPoolExecutor", Executor)
    request = {"id": "owned", "operation": "run", "duration": 300}
    if terminal:
        controller.run(ENVIRONMENTS["koreacentral"], request, container, "operator")
        assert all(lease.release.call_count == 1 for lease in leases)
        assert values["direct-tests/owned/result.json"]["verified"] is True
    else:
        with pytest.raises(RuntimeError, match="terminal"):
            controller.run(ENVIRONMENTS["koreacentral"], request, container, "operator")
        assert all(not lease.release.called for lease in leases)
        assert "direct-tests/owned/result.json" not in values
    assert all(lease.acquire.call_args.kwargs == {"lease_duration": -1} for lease in leases)


def test_non_app_skill_frontmatter_and_resource_links_are_valid():
    root = controller.ROOT.parent
    skill = root / ".github/skills/caldova-bank-non-app-benchmark/SKILL.md"
    text = skill.read_text()
    assert text.startswith("---\nname: caldova-bank-non-app-benchmark\n")
    assert "\ndescription: '" in text and len(text.split("---", 2)[1]) < 1200
    assert "tools.non_app_benchmark check" in text and "tools.non_app_benchmark run" in text
    assert (skill.parent / "../../../caldovabank/tools/non_app_benchmark.py").resolve().is_file()


def test_database_bootstrap_updates_catalog_before_installing_exact_package():
    source = ast.parse((controller.ROOT / "app/bootstrap.py").read_text())
    function = next(node for node in source.body if isinstance(node, ast.FunctionDef)
                    and node.name == "configure_database")
    commands = [node for node in ast.walk(function) if isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name) and node.func.id == "command"
                and node.args and isinstance(node.args[0], ast.List)]
    prefixes = [(node.lineno, [value.value for value in node.args[0].elts[:2]
                               if isinstance(value, ast.Constant)]) for node in commands]
    updates = [line for line, prefix in prefixes if prefix == ["apt-get", "update"]]
    installs = [line for line, prefix in prefixes if prefix == ["apt-get", "install"]]
    assert updates and installs and min(updates) < min(installs)
