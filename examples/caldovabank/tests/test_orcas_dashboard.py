import copy
import datetime
import json
import os
import subprocess
import sys
from unittest.mock import MagicMock

import pytest

from app import database, orcas
from app.environment import current
from tools import orcas_dashboard as dashboard


@pytest.fixture
def selected(monkeypatch):
    monkeypatch.setenv("BANK_ENVIRONMENT", "orcas-pmteam")
    return current()


def test_orcas_scope_does_not_redirect_original_korea(selected):
    from app.environment import ENVIRONMENTS
    assert selected.resource_group == "caldovabank-krc-orcas-pl-rg"
    assert selected.database_name == "caldova_bare"
    assert selected.horizon_pool == "benchmark"
    assert selected.worker_memory_gib == 64
    assert selected.zones == ("3", "2", "1")
    assert ENVIRONMENTS["koreacentral"].resource_group == "caldovabank-krc-rg"
    assert ENVIRONMENTS["centralus"].database_name == "caldova_bank"


def test_original_completed_count_and_run_proofs_are_adoptable():
    # Does not connect to either database or invoke a benchmark.
    if not dashboard.bare.path("data-verified").exists():
        pytest.skip("Optional retained operator evidence unavailable")
    proofs = dashboard.original_proofs()
    assert set(proofs) == {"horizon", "selfhost"}
    assert proofs["horizon"]["binary_hash"] == proofs["selfhost"]["binary_hash"]
    assert proofs["selfhost"]["original_history_after"] == 1023103
    assert proofs["horizon"]["original_history_after"] == 3181764


def test_exact_creation_allowlist_rejects_existing_resource_and_modification():
    operator = "11111111-1111-1111-1111-111111111111"
    resources = dashboard.expected_resources(operator)
    assert len(resources) == 24
    changes = [{"resourceId": r, "changeType": "Create"} for r in resources]
    dashboard.check_changes(changes, operator)
    for changed in (
        changes[:-1],
        [*changes, {"resourceId": dashboard.bare.VM, "changeType": "Modify"}],
        [{**changes[0], "changeType": "Modify"}, *changes[1:]],
        [*changes, changes[0]],
        [*changes, {"resourceId": dashboard.PREFIX.replace(dashboard.GROUP, "other") +
                   "/providers/Microsoft.Web/sites/other", "changeType": "Create"}],
    ):
        with pytest.raises(RuntimeError):
            dashboard.check_changes(changed, operator)


def test_secret_grants_are_separate_and_exactly_scoped_after_secret_creation():
    operator = "11111111-1111-1111-1111-111111111111"
    ids = dashboard.expected_resources(operator, secret_access=True)
    assert len(ids) == 2
    assert all("/secrets/" in value and "/roleAssignments/" in value for value in ids)
    changes = [{"resourceId": value, "changeType": "Create"} for value in ids]
    dashboard.check_changes(changes, operator, secret_access=True)
    with pytest.raises(RuntimeError):
        dashboard.check_changes(changes, operator)
    foundation = (dashboard.ROOT / dashboard.TEMPLATE).read_text()
    assert "secretReader" not in foundation
    assert "resource selfhostSecret" not in foundation


def test_existing_runner_stays_horizon_and_new_runner_is_postgres():
    assert dashboard.RUNNERS == {
        "horizon": "caldova-bare-pgbench", "selfhost": "caldova-orcas-postgres-runner",
    }
    source = (dashboard.ROOT / dashboard.TEMPLATE).read_text()
    assert "sourceAddressPrefix: '${postgresAddress}/32'" in source
    assert "destinationPortRange: '5432'" in source
    assert "caldova-orcas-postgres-runner" in source
    assert "caldova-orcas-horizon-runner" not in source


def test_local_controller_fixes_do_not_change_deployed_source_identity(monkeypatch):
    deployed = {"app/worker.py": "worker", dashboard.TEMPLATE: "infra",
                "tools/orcas_dashboard.py": "old-controller"}
    monkeypatch.setattr(dashboard, "sources", lambda: {
        **deployed, "tools/orcas_dashboard.py": "fixed-controller",
    })
    assert dashboard.same_deployed_sources(deployed)
    assert not dashboard.same_deployed_sources({**deployed, "app/worker.py": "different"})
    assert not dashboard.same_deployed_sources({**deployed, dashboard.TEMPLATE: "different"})


@pytest.mark.parametrize("value", [
    "2026-10-30T00:40:12.1358199+00:00",
    "2026-10-30T00:40:12.135819Z",
    "2026-10-30T09:40:12.135819+09:00",
])
def test_arm_deployment_timestamp_preserves_utc_time(value):
    expected = datetime.datetime(2026, 10, 30, 0, 40, 12, 135819,
                                 tzinfo=datetime.timezone.utc).timestamp()
    assert dashboard.deployment_timestamp(value) == expected


@pytest.mark.parametrize("value", [None, "", "invalid", "2026-10-30T00:40:12"])
def test_arm_deployment_timestamp_rejects_missing_timezone_or_invalid_value(value):
    with pytest.raises(RuntimeError, match="timestamp unavailable"):
        dashboard.deployment_timestamp(value)


def test_dashboard_only_release_does_not_change_live_worker_source_identity(monkeypatch):
    baseline = {"app/auth.py": "old-auth", "app/main.py": "old-main",
                "app/templates/index.html": "old-ui", "app/worker.py": "worker"}
    monkeypatch.setattr(dashboard, "sources", lambda: {
        **baseline, "app/auth.py": "public-auth", "app/main.py": "new-main",
        "app/templates/index.html": "new-ui",
    })
    assert dashboard.same_deployed_sources(baseline)
    assert not dashboard.same_deployed_sources({**baseline, "app/worker.py": "different"})


def test_zip_recovery_rejects_pending_deployment_before_submission(monkeypatch):
    monkeypatch.setattr(dashboard, "path", lambda *args: MagicMock(read_text=lambda: json.dumps({
        "scope": dashboard.PREFIX, "sha256": "original",
    })))
    monkeypatch.setattr(dashboard, "get", lambda *args: {"value": [
        {"name": "original", "properties": {"status": 1, "complete": False}},
    ]})
    with pytest.raises(RuntimeError, match="still pending"):
        dashboard.require_settled_failed_package(None)


def test_zip_recovery_requires_inspected_terminal_failure(monkeypatch):
    monkeypatch.setattr(dashboard, "path", lambda *args: MagicMock(read_text=lambda: json.dumps({
        "scope": dashboard.PREFIX, "sha256": "original",
    })))
    monkeypatch.setattr(dashboard, "get", lambda *args: {"value": [
        {"name": "original", "properties": {"status": 3, "complete": True}},
        {"name": "temp-old", "properties": {"status": 0, "complete": False}},
    ]})
    assert dashboard.require_settled_failed_package(None)["sha256"] == "original"


@pytest.mark.parametrize("host,route", [
    ("evil.example", "/api/zipdeploy"),
    ("other.scm.azurewebsites.net", "/api/zipdeploy"),
    ("caldova-bank-orcas-dashboard.scm.azurewebsites.net", "/untrusted"),
])
def test_bearer_token_is_never_sent_outside_approved_scm(host, route):
    arm = MagicMock()
    with pytest.raises(RuntimeError, match="SCM scope"):
        dashboard.scm_request(arm, host, "GET", route)
    arm.credential.get_token.assert_not_called()


def test_private_postgres_access_changes_only_one_tls_client_rule():
    from tools.orcas_dashboard_runner import postgres_access_config
    original = {
        "name": "primary", "scope": "caldova-bare-postgres-ha",
        "postgresql": {"data_dir": "/pgdata/17/main", "pg_hba": [
            "local all postgres peer", "hostssl all caldova 10.74.3.4/32 scram-sha-256",
        ]}, "other": {"preserved": True},
    }
    before = copy.deepcopy(original)
    changed = postgres_access_config(original, "primary")
    assert original == before
    assert changed["postgresql"]["pg_hba"][-1] == "hostssl all caldova 10.74.3.5/32 scram-sha-256"
    changed["postgresql"]["pg_hba"].pop()
    assert changed == before
    with pytest.raises(RuntimeError, match="never replay"):
        postgres_access_config(postgres_access_config(original, "primary"), "primary")
    with pytest.raises(RuntimeError, match="configuration required"):
        postgres_access_config(original, "standby")


@pytest.mark.parametrize("operation", ["bootstrap", "seed", "reinitialize", "reset"])
def test_orcas_maintenance_is_always_blocked_before_sql(selected, monkeypatch, operation):
    connect = MagicMock()
    monkeypatch.setattr(database, "connect", connect)
    with pytest.raises(RuntimeError, match="cannot bootstrap"):
        database.maintenance(None, operation, 1333300000, MagicMock())
    connect.assert_not_called()


def adoption(target):
    return {"target": target, "database": "caldova_bare", "scale": 13333,
            "original_counts": orcas.COUNTS, "original_run_id": orcas.RUNS[target],
            "exact_count_proof": True, "primary_keys_verified": True,
            "schema_hash": "schema", "binary_hash": "binary", "proof_sha256": "proof"}


@pytest.mark.parametrize("field,value", [
    ("database", "caldova_bank"), ("scale", 16000), ("original_counts", {}),
    ("exact_count_proof", False), ("original_run_id", "invented"),
    ("primary_keys_verified", False), ("schema_hash", None), ("binary_hash", ""),
])
def test_no_fabricated_adoption_fallback(selected, store, field, value):
    proof = adoption("selfhost")
    store.write("adoption/selfhost.json", proof)
    assert orcas.validate_adoption(store, "selfhost") == proof
    proof[field] = value
    store.write("adoption/selfhost.json", proof)
    with pytest.raises(RuntimeError, match="Original exact"):
        orcas.validate_adoption(store, "selfhost")


def test_same_original_cli_advisory_key_is_retained_for_entire_run(selected, monkeypatch):
    connection = MagicMock()
    connection.__enter__.return_value = connection
    connection.execute.return_value.fetchone.return_value = (True,)
    monkeypatch.setattr(database, "connect", lambda *args: connection)
    with orcas.exclusion(None) as ownership:
        ownership.check()
        connection.__exit__.assert_not_called()
        assert connection.execute.call_args.args == (
            "SELECT pg_try_advisory_lock(%s)", (746331333,))
    connection.__exit__.assert_called_once()


def test_original_cli_ownership_blocks_dashboard(selected, monkeypatch):
    connection = MagicMock()
    connection.__enter__.return_value = connection
    connection.execute.return_value.fetchone.return_value = (False,)
    monkeypatch.setattr(database, "connect", lambda *args: connection)
    with pytest.raises(RuntimeError, match="Original CLI"):
        with orcas.exclusion(None):
            pytest.fail("Native worker must not be reached")


def test_orcas_schema_inspection_never_recounts_population(selected):
    connection = MagicMock()
    connection.execute.side_effect = [
        MagicMock(),
        MagicMock(fetchone=lambda: ("caldova_bare",)),
        MagicMock(fetchall=lambda: [(name, "p") for name in sorted(orcas.COUNTS)]),
        MagicMock(fetchall=lambda: [(name, True, True) for name in
                                    sorted(set(orcas.COUNTS) - {"pgbench_history"})]),
        MagicMock(fetchall=lambda: [("pgbench_history", column, "integer", None, "YES")
                                    for column in ("tid", "bid", "aid", "delta", "mtime", "filler")]),
        MagicMock(fetchall=lambda: []), MagicMock(fetchall=lambda: []),
        MagicMock(fetchall=lambda: []),
    ]
    assert len(orcas.schema(connection)) == 64
    sql = " ".join(str(call.args[0]).lower() for call in connection.execute.call_args_list)
    assert "count(" not in sql and "benchmark_profile" not in sql
    assert not any(word in sql for word in ("insert ", "truncate ", "create ", "alter ", "vacuum "))


def test_no_active_run_can_be_adopted():
    container = MagicMock()
    container.download_blob.return_value.readall.return_value = json.dumps(
        {"id": "run", "phase": "running"})
    with pytest.raises(RuntimeError, match="Active run"):
        dashboard.no_active(container)


def test_runtime_archive_excludes_original_credentials_and_initializers():
    import io
    import zipfile
    package = zipfile.ZipFile(io.BytesIO(dashboard.archive()))
    names = package.namelist()
    assert "app/worker.py" in names and "app/orcas.py" in names
    assert "tools/orcas_dashboard_runner.py" in names
    assert not any(".azure" in name or ".dpapi" in name or ".pem" in name for name in names)
    assert "tools/bare_pgbench_client.py" not in names


def test_new_bicep_has_no_existing_database_vm_or_subnet_redeployment():
    source = (dashboard.ROOT / dashboard.TEMPLATE).read_text()
    assert "resource subnet" in source and "existing = {" in source
    for name in ("caldova-bare-pg-primary", "caldova-bare-pg-standby",
                 "caldova-bare-pgbench", "customData", "Microsoft.HorizonDB/clusters"):
        assert name not in source
    assert "scmIpSecurityRestrictionsUseMain: true" in source
    assert "ipSecurityRestrictionsDefaultAction: 'Deny'" in source
    assert "allow: false" in source


def test_selected_process_has_actual_scope_protocol_and_native_path():
    script = (
        "import json;from app import protocol,pgbench,database;"
        "print(json.dumps([protocol.HA_ENABLED,protocol.VIDEO_SCALE,pgbench.BINARY.as_posix(),database.DBNAME]));"
        "assert 'Public database access is disabled' in protocol.DISCLOSURE;"
        "assert 'existing public Azure-services access rule' not in protocol.DISCLOSURE"
    )
    result = subprocess.check_output(
        [sys.executable, "-c", script], cwd=dashboard.ROOT,
        env={**os.environ, "BANK_ENVIRONMENT": "orcas-pmteam", "COMPARISON_TOPOLOGY": "multi-zone-ha"},
        text=True, timeout=30)
    assert json.loads(result) == [True, 13333, "/opt/caldova-orcas-dashboard/native/pgbench", "caldova_bare"]


def test_different_compute_model_cannot_reuse_old_hardware_proof(selected, store, monkeypatch):
    monkeypatch.setattr(orcas, "arm_get", MagicMock(side_effect=[
        {"properties": {"network": {"publicAccess": "Disabled"}}},
        {"properties": {"computeModel": {"vCores": 16}}},
        {"value": []}, {"value": []},
    ]))
    monkeypatch.setattr(orcas, "validate_horizon_nodes", lambda *args: ([], []))
    proof = {"compute_model": {"vCores": 8}, "cores": 8, "memory_gib": 64,
             "capabilities_sha256": "provider"}
    store.write("adoption/horizon-hardware.json", copy.deepcopy(proof))
    with pytest.raises(RuntimeError, match="capability evidence"):
        orcas.hardware(store, "horizon")


def test_actual_orcas_pair_preserves_all_runtime_gates(selected, store, monkeypatch):
    from app import protocol
    monkeypatch.setattr(protocol, "HA_ENABLED", True)
    monkeypatch.setattr(protocol, "PROTOCOL", "banking-pgbench-ha-v3")
    values = {t: store.read(f"health/{t}.json") for t in ("selfhost", "horizon")}
    for target, inv in values.items():
        inv.update(server_version_num=170011, protocol=protocol.PROTOCOL,
                   pgbench_version="pgbench (PostgreSQL) 17.11",
                   worker_instance_id=target, worker_memory_gib=64, worker_sku="Standard_E8s_v6",
                   scale=13333, dataset_rows=1333300000, adopted_original_proof=True,
                   seed_hash="adopted-stock-pgbench-17.11-scale13333",
                   client_code_hash=protocol.application_hash(),
                   replicas=1, compute_ha=True,
                   ha={"healthy": True, "primary_zone": "3", "standby_zone": "2",
                       "sync_state": "sync", "standby_state": "streaming",
                       "healthy_quorum_voters": 3, "strict_synchronous": True})
        if target == "selfhost":
            inv["durability"]["full_page_writes"] = "on"
        else:
            inv.update(database_route="private-link", database_host=selected.horizon_public_host,
                       tls_verified=True, database_addresses=["10.74.1.4"],
                       network={"publicAccess": "Disabled", "azureServicesAllowed": False,
                                "privateEndpoint": {"verified": True, "addresses": ["10.74.1.4"]}})
    assert protocol.validate_pair(values) == []
    for target, field, value in (
        ("selfhost", "ha", {}), ("horizon", "adopted_original_proof", False),
        ("horizon", "network", {"publicAccess": "Enabled", "azureServicesAllowed": True}),
        ("horizon", "worker_instance_id", "selfhost"), ("selfhost", "observed_at", 0),
    ):
        changed = copy.deepcopy(values)
        changed[target][field] = value
        assert protocol.validate_pair(changed)


def test_additive_identity_patch_preserves_policy_identities_and_initialization(monkeypatch):
    old_mi = dashboard.resource("Microsoft.ManagedIdentity/userAssignedIdentities", "policy")
    new_mi = dashboard.identity(1)
    before = {"identity": {"type": "SystemAssigned, UserAssigned",
                           "userAssignedIdentities": {old_mi: {"principalId": "retained"}}},
              "properties": {"osProfile": {"customData": "immutable"},
                             "storageProfile": {"osDisk": {"name": "retained"}}}}
    after = copy.deepcopy(before)
    after["identity"]["userAssignedIdentities"][new_mi] = {}
    monkeypatch.setattr(dashboard, "get", MagicMock(side_effect=[before, after]))
    arm = MagicMock()
    dashboard.attach_identity(arm, "caldova-bare-pgbench", new_mi)
    body = arm.request.call_args.args[2]
    assert set(body) == {"identity"}
    assert body["identity"] == {
        "type": "SystemAssigned, UserAssigned",
        "userAssignedIdentities": {old_mi: {}, new_mi: {}}}


def test_package_success_requires_actual_fresh_successful_active_deployment(monkeypatch):
    owner = {"scope": dashboard.PREFIX, "at": 1700000000, "sha256": "package"}
    monkeypatch.setattr(dashboard, "path", lambda *args: MagicMock(read_text=lambda: json.dumps(owner)))
    save = MagicMock()
    monkeypatch.setattr(dashboard, "save", save)
    item = {"id": "actual-deployment", "properties": {
        "status": 4, "active": True,
        "receivedTime": datetime.datetime.fromtimestamp(
            owner["at"], datetime.timezone.utc).isoformat()}}
    monkeypatch.setattr(dashboard, "get", lambda *args: {"value": [item]})
    assert dashboard.package_status(None)["status"] == "Succeeded"
    for field, value in (("status", 3), ("active", False), ("receivedTime", "2020-01-01T00:00:00Z"),
                         ("receivedTime", "unknown")):
        bad = copy.deepcopy(item)
        bad["properties"][field] = value
        monkeypatch.setattr(dashboard, "get", lambda *args: {"value": [bad]})
        with pytest.raises(RuntimeError):
            dashboard.package_status(None)


def test_publication_never_opens_without_successful_strict_authentication(monkeypatch):
    from tools import orcas_dashboard_identity as auth
    monkeypatch.setattr(dashboard, "require_foundation", lambda *args: None)
    monkeypatch.setattr(dashboard, "package_status", lambda *args: {})
    monkeypatch.setattr(dashboard, "verify", lambda *args: None)
    monkeypatch.setattr(auth, "configure", lambda *args: {
        "operatorRestricted": False, "secretless": True})
    arm = MagicMock()
    with pytest.raises(RuntimeError, match="operator-only"):
        dashboard.publish(arm)
    arm.request.assert_not_called()


def test_publication_recloses_access_if_network_auth_verification_fails(monkeypatch):
    from tools import orcas_dashboard_identity as auth
    monkeypatch.setattr(dashboard, "require_foundation", lambda *args: None)
    monkeypatch.setattr(dashboard, "package_status", lambda *args: {})
    monkeypatch.setattr(dashboard, "verify", lambda *args: None)
    monkeypatch.setattr(auth, "configure", lambda *args: {
        "operatorRestricted": True, "secretless": True, "appId": "app",
        "origin": "https://caldova-bank-orcas-dashboard.azurewebsites.net"})
    monkeypatch.setattr(auth, "verify_auth", lambda *args: None)
    config = {"ipSecurityRestrictionsDefaultAction": "Deny"}
    def get(_arm, identifier, *args):
        if "/basicPublishingCredentialsPolicies/" in identifier:
            return {"properties": {"allow": False}}
        if identifier.endswith("/config/web"):
            return {"properties": config}
        if identifier.endswith("/config/authsettingsV2"):
            return {"properties": {}}
        return {"properties": {"enabledHostNames": ["caldova-bank-orcas-dashboard.scm.azurewebsites.net"]}}
    monkeypatch.setattr(dashboard, "get", get)
    monkeypatch.setattr(dashboard, "anonymous_probe", MagicMock(side_effect=RuntimeError("not secure")))
    arm = MagicMock()
    with pytest.raises(RuntimeError, match="not secure"):
        dashboard.publish(arm)
    assert arm.request.call_count == 2
    assert arm.request.call_args.args[2]["properties"]["ipSecurityRestrictionsDefaultAction"] == "Deny"
    assert arm.request.call_args.args[2]["properties"]["scmIpSecurityRestrictionsDefaultAction"] == "Deny"


def test_advisory_freshness_watchdog_blocks_silent_hung_session(selected, monkeypatch):
    connection = MagicMock()
    connection.__enter__.return_value = connection
    connection.execute.return_value.fetchone.return_value = (True,)
    monkeypatch.setattr(database, "connect", lambda *args: connection)
    clock = [0]
    monkeypatch.setattr(orcas.time, "monotonic", lambda: clock[0])
    with orcas.exclusion(None) as ownership:
        ownership.check()
        clock[0] = 9
        with pytest.raises(RuntimeError, match="ownership lost"):
            ownership.check()
