import json
import importlib.util
from pathlib import Path
import sys
import time
import types

import pytest
from cryptography import x509
from cryptography.x509.oid import ExtendedKeyUsageOID

from app import discovery, protocol
from app.ha import NODES, patroni_config, replication_evidence
from tools.ha_activate import create_bundles


def statuses():
    return {"primary": {"role": "primary", "state": "running"},
            "standby": {"role": "replica", "state": "running"}}


def config():
    return {"synchronous_mode": True, "synchronous_mode_strict": True, "synchronous_node_count": 1}


def test_patroni_is_strict_synchronous_with_three_tls_voters_and_no_destructive_rejoin():
    result = patroni_config("standby", {"api_password": "fixture", "replication_password": "fixture"})
    assert result["bootstrap"]["dcs"] | config() == result["bootstrap"]["dcs"]
    assert result["etcd3"]["protocol"] == "https"
    assert len(result["etcd3"]["hosts"].split(",")) == 3
    assert result["postgresql"]["authentication"]["replication"]["sslmode"] == "verify-ca"
    assert result["postgresql"]["parameters"]["full_page_writes"] == "on"
    assert result["postgresql"]["parameters"]["fsync"] == "on"
    assert result["postgresql"]["parameters"]["synchronous_commit"] == "on"
    assert result["postgresql"]["remove_data_directory_on_diverged_timelines"] is False
    assert result["postgresql"]["remove_data_directory_on_rewind_failure"] is False
    with pytest.raises(ValueError):
        patroni_config("quorum", {})


@pytest.mark.parametrize("state,sync,address,voters,strict,valid", [
    ("streaming", "sync", "10.42.1.5", 3, True, True),
    ("streaming", "async", "10.42.1.5", 3, True, False),
    ("catchup", "sync", "10.42.1.5", 3, True, False),
    ("streaming", "sync", "10.42.1.4", 3, True, False),
    ("streaming", "sync", "10.42.1.5", 2, True, False),
    ("streaming", "sync", "10.42.1.5", 3, False, False),
])
def test_readiness_requires_actual_synchronous_streaming_and_strict_config(
        state, sync, address, voters, strict, valid):
    live = dict(config(), synchronous_mode_strict=strict)
    if valid:
        result = replication_evidence(statuses(), [[state, sync, address]], voters, live)
        assert result["healthy"] is True
        assert {result["primary_zone"], result["standby_zone"]} == {"1", "2"}
    else:
        with pytest.raises(RuntimeError):
            replication_evidence(statuses(), [[state, sync, address]], voters, live)


def test_replication_readiness_accepts_reversed_primary_after_failover():
    observed = statuses()
    observed["primary"]["role"], observed["standby"]["role"] = "replica", "primary"
    result = replication_evidence(observed, [["streaming", "sync", "10.42.1.4"]], 3, config())
    assert result["primary_zone"] == "2"
    assert result["standby_zone"] == "1"


def ha_inventories(store):
    inventories = {t: store.read(f"health/{t}.json") for t in ("selfhost", "horizon")}
    for target, value in inventories.items():
        value.update(replicas=1, compute_ha=True, protocol="banking-pgbench-ha-v3",
                     observed_at=time.time(), ha={
                         "primary_zone": "1", "standby_zone": "2", "healthy": True,
                     })
        if target == "selfhost":
            value["durability"]["full_page_writes"] = "on"
            value["ha"].update(sync_state="sync", standby_state="streaming",
                               healthy_quorum_voters=3, strict_synchronous=True)
    return inventories


def test_ha_protocol_has_per_target_durability_and_rejects_standalone_or_async(store, monkeypatch):
    monkeypatch.setattr(protocol, "HA_ENABLED", True)
    monkeypatch.setattr(protocol, "PROTOCOL", "banking-pgbench-ha-v3")
    inventories = ha_inventories(store)
    assert protocol.validate_pair(inventories) == []
    inventories["selfhost"]["ha"]["sync_state"] = "async"
    assert any("synchronous streaming" in e for e in protocol.validate_pair(inventories))
    inventories["selfhost"]["ha"]["sync_state"] = "sync"
    inventories["selfhost"]["durability"]["full_page_writes"] = "off"
    assert any("full_page_writes=on" in e for e in protocol.validate_pair(inventories))
    inventories["selfhost"]["durability"]["full_page_writes"] = "on"
    inventories["horizon"].update(replicas=0, compute_ha=False)
    assert any("compute topology" in e for e in protocol.validate_pair(inventories))


def test_japan_ha_protocol_requires_the_explicitly_approved_zones(store, monkeypatch):
    monkeypatch.setenv("BANK_ENVIRONMENT", "japaneast")
    monkeypatch.setattr(protocol, "HA_ENABLED", True)
    monkeypatch.setattr(protocol, "PROTOCOL", "banking-pgbench-ha-v3")
    inventories = ha_inventories(store)
    from app.environment import ENVIRONMENTS
    inventories["horizon"].update(
        network_private=False, database_route="azure-services",
        database_host=ENVIRONMENTS["japaneast"].horizon_public_host, tls_verified=True)
    assert any("cross-zone" in error for error in protocol.validate_pair(inventories))
    for value in inventories.values():
        value["ha"].update(primary_zone="3", standby_zone="1")
    assert protocol.validate_pair(inventories) == []


def test_horizon_ha_discovery_rejects_same_zone_or_unhealthy_standby(store, monkeypatch):
    monkeypatch.setattr(discovery, "HA_ENABLED", True)
    monkeypatch.setenv("HORIZON_ID", "/bank")
    replicas = [{"properties": {"role": "ReadWrite", "status": "Succeeded", "availabilityZone": "1"}},
                {"properties": {"role": "Read", "status": "Succeeded", "availabilityZone": "1"}}]
    monkeypatch.setattr(discovery, "arm_get", lambda _, resource, version:
                        {"value": replicas} if resource.endswith("/replicas") else {"properties": {}})
    with pytest.raises(RuntimeError, match="topology"):
        discovery.hardware(store, "horizon")
    replicas[1]["properties"].update(availabilityZone="2", status="Updating")
    with pytest.raises(RuntimeError, match="topology"):
        discovery.hardware(store, "horizon")


class Vault:
    def __init__(self):
        from tools.credentials import certificates
        self.values = certificates()

    def get_secret(self, name):
        from azure.core.exceptions import ResourceNotFoundError
        if name not in self.values:
            raise ResourceNotFoundError()
        return types.SimpleNamespace(value=self.values[name])

    def set_secret(self, name, value, tags):
        self.values[name] = value


def test_quorum_credentials_have_ip_tls_and_no_database_password_or_key():
    vault = Vault()
    create_bundles(vault)
    before = dict(vault.values)
    create_bundles(vault)
    assert vault.values == before
    for node in NODES:
        value = json.loads(vault.values[f"ha-{node}"])
        ca = x509.load_pem_x509_certificate(value["ca.crt"].encode())
        cert = x509.load_pem_x509_certificate(value["node.crt"].encode())
        cert.verify_directly_issued_by(ca)
        usage = cert.extensions.get_extension_for_class(x509.ExtendedKeyUsage).value
        assert ExtendedKeyUsageOID.CLIENT_AUTH in usage and ExtendedKeyUsageOID.SERVER_AUTH in usage
        if node == "quorum":
            assert "replication_password" not in value and "db-tls-key" not in value
    del vault.values["ha-standby"]
    with pytest.raises(RuntimeError, match="Incomplete"):
        create_bundles(vault)


@pytest.fixture
def bootstrap(monkeypatch):
    if sys.platform == "win32":
        monkeypatch.setitem(sys.modules, "pwd", types.SimpleNamespace())
    spec = importlib.util.spec_from_file_location(
        "ha_bootstrap_test", Path(__file__).parents[1] / "app" / "ha_bootstrap.py",
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_standby_rejects_wrong_mounted_disk(bootstrap, monkeypatch):
    monkeypatch.setattr(bootstrap.subprocess, "check_output", lambda *a, **kw: "wrong-device\n")
    with pytest.raises(RuntimeError, match="approved persistent LUN0"):
        bootstrap.verify_mount("approved-device")
    monkeypatch.setattr(bootstrap.subprocess, "check_output", lambda *a, **kw: "approved-device\n")
    bootstrap.verify_mount("approved-device")


def test_secret_grant_propagation_is_bounded_and_only_retries_forbidden(bootstrap, monkeypatch):
    from azure.core.exceptions import HttpResponseError
    import azure.identity
    import azure.keyvault.secrets
    calls = []
    forbidden = HttpResponseError("role propagation")
    forbidden.status_code = 403
    responses = [forbidden, types.SimpleNamespace(value=json.dumps({
        "node": "standby", "cluster": bootstrap.CLUSTER,
    }))]

    def get_secret(name):
        calls.append(name)
        result = responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(azure.identity, "ManagedIdentityCredential", lambda **kw: object())
    monkeypatch.setattr(azure.keyvault.secrets, "SecretClient", lambda *a: types.SimpleNamespace(get_secret=get_secret))
    monkeypatch.setattr(bootstrap.time, "sleep", lambda _: None)
    assert bootstrap.bundle("standby", "fixture")["node"] == "standby"
    assert len(calls) == 2
    responses.append(forbidden)
    clock = iter([0, 901])
    monkeypatch.setattr(bootstrap.time, "monotonic", lambda: next(clock))
    with pytest.raises(HttpResponseError):
        bootstrap.bundle("standby", "fixture")


def test_population_sql_timeout_covers_statement_deadline(bootstrap, monkeypatch):
    recorded = {}

    def execute(args, **kwargs):
        recorded.update(kwargs)
        return types.SimpleNamespace(stdout="fixture\n")

    monkeypatch.setattr(bootstrap.subprocess, "run", execute)
    assert bootstrap.sql("SELECT 1") == "fixture"
    assert recorded["timeout"] > 3600


def test_postgres_config_parent_is_public_without_chmod_private_children(bootstrap, monkeypatch):
    from unittest.mock import MagicMock

    directory = MagicMock()
    monkeypatch.setattr(bootstrap, "Path", lambda value: directory)
    monkeypatch.setattr(bootstrap, "run", lambda *a, **kw: None)
    directory.__truediv__.return_value.exists.return_value = False
    write = MagicMock()
    monkeypatch.setattr(bootstrap, "write", write)
    bootstrap.prepare_postgres_config()
    directory.parent.chmod.assert_called_once_with(0o755)
    directory.chmod.assert_not_called()
    assert write.call_args.kwargs["mode"] == 0o640


def test_primary_adoption_waits_for_running_api_and_times_out(bootstrap, monkeypatch):
    responses = [{"role": "primary", "state": "starting"}, {"role": "primary", "state": "running"}]
    monkeypatch.setattr(bootstrap, "patroni_status", lambda _: responses.pop(0))
    monkeypatch.setattr(bootstrap.time, "sleep", lambda _: None)
    bootstrap.wait_primary()
    monkeypatch.setattr(bootstrap, "patroni_status", lambda _: {"state": "starting"})
    clock = iter([0, 901])
    monkeypatch.setattr(bootstrap.time, "monotonic", lambda: next(clock))
    with pytest.raises(TimeoutError, match="adoption"):
        bootstrap.wait_primary()


def test_fresh_primary_refuses_nonempty_schema_before_any_mutation(bootstrap, monkeypatch):
    monkeypatch.setenv("BANK_ENVIRONMENT", "koreacentral")
    monkeypatch.setattr(bootstrap, "quorum_health", lambda: 3)
    statements = []

    def sql(statement, *args):
        statements.append(statement)
        return "/pgdata/17/main|170011|f"

    monkeypatch.setattr(bootstrap, "sql", sql)
    monkeypatch.setattr(bootstrap, "data_snapshot", lambda _: {
        "accounts": 1, "branches": 0, "tellers": 0, "history": 0, "sample": None,
        "scale": None, "version": "170011", "system_identifier": "123"})
    with pytest.raises(RuntimeError, match="exactly empty"):
        bootstrap.start_postgres("primary", {}, baseline_mode="fresh-empty")
    assert len(statements) == 1


@pytest.mark.parametrize("region,valid", [("KoreaCentral", True), ("koreacentral", True),
                                         ("centralus", False)])
def test_ha_vm_scope_accepts_imds_region_case_not_another_region(bootstrap, monkeypatch, region, valid):
    import io
    from app.environment import current
    monkeypatch.setenv("BANK_ENVIRONMENT", "koreacentral")
    scope = current()
    value = {"name": "caldova-database", "location": region, "zone": "1",
             "subscriptionId": scope.subscription, "resourceGroupName": scope.resource_group}
    monkeypatch.setattr(bootstrap.urllib.request, "build_opener", lambda *_: types.SimpleNamespace(
        open=lambda *a, **kw: io.StringIO(json.dumps(value))))
    if valid:
        bootstrap.vm_scope("primary")
    else:
        with pytest.raises(RuntimeError, match="scope mismatch"):
            bootstrap.vm_scope("primary")


def test_verify_refuses_incorrect_durability(bootstrap, monkeypatch):
    monkeypatch.setattr(sys, "argv", ["ha_bootstrap", "verify", "--node", "primary", "--client-id", "fixture"])
    monkeypatch.setattr(bootstrap, "vm_scope", lambda _: None)
    monkeypatch.setattr(bootstrap, "quorum_health", lambda: 3)
    monkeypatch.setattr(bootstrap, "patroni_status", lambda _: {})
    monkeypatch.setattr(bootstrap, "sql", lambda query: "off|on|on|on" if "current_setting" in query else "")
    with pytest.raises(RuntimeError, match="durability"):
        bootstrap.main()


def test_standby_external_config_is_present_and_existing_ident_is_preserved(bootstrap, monkeypatch, tmp_path):
    monkeypatch.setattr(bootstrap, "Path", lambda _: tmp_path)
    monkeypatch.setattr(bootstrap, "run", lambda *a, **kw: None)
    monkeypatch.setattr(bootstrap, "write", lambda path, content, **kw: path.write_text(content))
    bootstrap.prepare_postgres_config()
    assert (tmp_path / "conf.d").is_dir()
    (tmp_path / "pg_ident.conf").write_text("existing mapping\n")
    bootstrap.prepare_postgres_config()
    assert (tmp_path / "pg_ident.conf").read_text() == "existing mapping\n"


def test_ha_reporter_loads_configuration_before_running_ha_reporter(bootstrap, monkeypatch, tmp_path):
    import os
    from app import ha, store
    (tmp_path / "agent.json").write_text(json.dumps({"COMPARISON_TOPOLOGY": "multi-zone-ha"}))
    monkeypatch.setattr(bootstrap, "DIRECTORY", tmp_path)
    monkeypatch.setattr(bootstrap, "vm_scope", lambda _: None)
    monkeypatch.setattr(sys, "argv", ["ha_bootstrap", "report", "--node", "standby", "--client-id", "fixture"])
    monkeypatch.setenv("COMPARISON_TOPOLOGY", "single-primary")
    monkeypatch.setattr(store, "Store", lambda: "fixture")

    def report(value):
        assert value == "fixture"
        assert os.environ["COMPARISON_TOPOLOGY"] == "multi-zone-ha"
        raise RuntimeError("ha reporter called")

    monkeypatch.setattr(ha, "database_report", report)
    with pytest.raises(RuntimeError, match="ha reporter called"):
        bootstrap.main()


def test_etcd_bootstrap_explicitly_enables_patroni_http_gateway(bootstrap):
    import ast
    tree = ast.parse(Path(bootstrap.__file__).read_text())
    config = next(
        node for node in ast.walk(tree)
        if isinstance(node, ast.Dict)
        and any(isinstance(key, ast.Constant) and key.value == "initial-cluster" for key in node.keys)
    )
    fields = {key.value: value for key, value in zip(config.keys, config.values)}
    assert ast.literal_eval(fields["enable-grpc-gateway"]) is True


@pytest.fixture
def activation_root(tmp_path, monkeypatch):
    import hashlib
    from tools import ha_activate
    (tmp_path / "dist").mkdir()
    (tmp_path / ".azure").mkdir()
    meta = {"sourceFiles": {}}
    for name in ("workers.zip", "app.zip"):
        (tmp_path / "dist" / name).write_bytes(b"fixture")
        meta[name] = hashlib.sha256(b"fixture").hexdigest()
    (tmp_path / "dist" / "build.json").write_text(json.dumps(meta))
    (tmp_path / ".azure" / "deployment-plan.md").write_text("Status: Validated")
    monkeypatch.setattr(ha_activate, "ROOT", tmp_path)
    control = types.SimpleNamespace(get_blob_client=lambda name: name)
    monkeypatch.setattr(ha_activate, "BlobServiceClient", lambda *a, **kw:
                        types.SimpleNamespace(get_container_client=lambda _: control))
    return ha_activate, tmp_path / "dist" / "ha-activation-leases.local.json"


def test_resume_refuses_incomplete_original_lease_set(activation_root):
    module, path = activation_root
    path.write_text(json.dumps([{"blob": "maintenance.json", "id": "fixture"}]))
    with pytest.raises(RuntimeError, match="exactly the two original"):
        module.activate(object(), resume_after_primary=True)
    assert path.exists()


def test_failed_resume_renewal_never_releases_original_exclusions(activation_root, monkeypatch):
    module, path = activation_root
    original = json.dumps([{"blob": name, "id": "fixture-"+name}
                           for name in ("maintenance.json", "active.json")])
    path.write_text(original)

    def failed_renewal():
        raise RuntimeError("renewal failure")

    monkeypatch.setattr(module, "BlobLeaseClient", lambda *a, **kw:
                        types.SimpleNamespace(renew=failed_renewal))
    with pytest.raises(RuntimeError, match="renewal failure"):
        module.activate(object(), resume_after_primary=True)
    assert path.read_text() == original


def test_unknown_acquire_outcome_preserves_proposed_lease_id(activation_root, monkeypatch):
    module, path = activation_root

    def acquire(**kwargs):
        raise TimeoutError("unknown remote outcome")

    monkeypatch.setattr(module, "BlobServiceClient", lambda *a, **kw:
                        types.SimpleNamespace(get_container_client=lambda _:
                                              types.SimpleNamespace(get_blob_client=lambda _:
                                                                    types.SimpleNamespace(acquire_lease=acquire))))
    with pytest.raises(TimeoutError):
        module.activate(object())
    record = json.loads(path.read_text())
    assert record[0]["blob"] == "maintenance.json" and record[0]["id"]


@pytest.mark.parametrize("change", [None, "accounts", "history", "sample", "system_identifier", "missing-baseline"])
def test_data_recovery_requires_original_exact_counts_and_preservation_baseline(change):
    from tools.ha_activate import validate_preserved_data
    baseline = {"history": 258877, "sample": "f"*32, "scale": 16000,
                "version": "170011", "system_identifier": "123456789"}
    value = dict(baseline, accounts=1600000000, branches=16000, tellers=160000)
    counts = {"primary": dict(value), "standby": dict(value)}
    if change == "missing-baseline":
        baseline.pop("sample")
    elif change:
        counts["standby"][change] = "wrong"
    if change:
        with pytest.raises(RuntimeError):
            validate_preserved_data(counts, baseline)
    else:
        validate_preserved_data(counts, baseline)


@pytest.mark.parametrize("standby_state,standby_zone,cores,valid", [
    ("Succeeded", "2", 8, True), ("Updating", "2", 8, False),
    ("Succeeded", "1", 8, False), ("Succeeded", "2", 16, False),
])
def test_existing_horizon_standby_must_be_verified_and_is_never_recreated(
        monkeypatch, standby_state, standby_zone, cores, valid):
    from tools import ha_activate
    replicas = [
        {"name": "caldova-bank-database-replica-1",
         "properties": {"role": "ReadWrite", "status": "Succeeded", "availabilityZone": "1"}},
        {"name": "caldova-bank-database-standby",
         "properties": {"role": "Read", "status": standby_state, "availabilityZone": standby_zone}},
    ]
    monkeypatch.setattr(ha_activate, "arm", lambda credential, resource, version:
                        {"value": replicas} if resource.endswith("/replicas") else
                        {"properties": {"computeModel": {"vCores": cores, "computeProcessor": "Intel",
                                                        "type": "Provisioned"}}})

    def no_create(*a, **kw):
        raise AssertionError("Existing replica creation must not be replayed")

    monkeypatch.setattr(ha_activate, "cli", no_create)
    if valid:
        ha_activate.ensure_horizon_standby(object())
    else:
        with pytest.raises(RuntimeError):
            ha_activate.ensure_horizon_standby(object())


@pytest.mark.parametrize("topology", [None, "single-primary", "multi-zone-ha", "unknown"])
def test_agent_unit_sets_validated_topology_before_python_imports(topology):
    import ast
    source = Path(__file__).parents[1] / "infra" / "loader.py"
    tree = ast.parse(source.read_text())
    statements = next(node.body for node in tree.body if isinstance(node, ast.Try))
    index = next(i for i, node in enumerate(statements)
                 if isinstance(node, ast.Assign) and isinstance(node.targets[0], ast.Name)
                 and node.targets[0].id == "topology")
    block = ast.Module(body=statements[index:index+3], type_ignores=[])
    written = []
    namespace = {
        "CONFIG": {} if topology is None else {"COMPARISON_TOPOLOGY": topology},
        "Path": lambda _: types.SimpleNamespace(write_text=written.append),
    }
    if topology == "unknown":
        with pytest.raises(ValueError, match="topology"):
            exec(compile(block, str(source), "exec"), namespace)
        assert not written
    else:
        exec(compile(block, str(source), "exec"), namespace)
        assert f"Environment=COMPARISON_TOPOLOGY={topology or 'single-primary'}\n" in written[0]
