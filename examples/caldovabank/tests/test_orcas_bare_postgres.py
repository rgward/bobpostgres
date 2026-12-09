import base64
import copy
import json
import io
from pathlib import Path
import types
from unittest.mock import MagicMock

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
import pytest

from app import ha
from tools import bare_postgres_node as node, orcas_bare_postgres as control
from tools.credentials import certificates
from tools.ha_activate import certificate_bundles


def changes():
    return [{"resourceId": value, "changeType": "Create"} for value in control.expected_resources()]


def test_postgres_preview_is_exactly_fourteen_new_resources():
    assert len(control.expected_resources()) == 14
    control.check_changes(changes())
    for changed in ([], changes()[:-1], changes() * 2,
                    [{"resourceId": control.link.CLUSTER_ID, "changeType": "Modify"}],
                    [{"resourceId": control.bare.VM, "changeType": "Delete"}]):
        with pytest.raises(RuntimeError):
            control.check_changes(changed)
    changed = changes()
    changed[0]["resourceId"] = changed[0]["resourceId"].replace(control.link.GROUP, "foreign-group")
    with pytest.raises(RuntimeError, match="crosses"):
        control.check_changes(changed)


def test_provider_preview_supports_observed_wrapped_and_direct_results_but_no_ambiguity():
    actual = changes()
    assert control.preview_changes({"status": "Succeeded", "properties": {"changes": actual}}) == actual
    assert control.preview_changes({"status": "Succeeded", "changes": actual}) == actual
    with pytest.raises(RuntimeError, match="Conflicting"):
        control.preview_changes({"changes": actual, "properties": {"changes": actual[:-1]}})
    with pytest.raises(RuntimeError):
        control.preview_changes({"status": "Succeeded"})


def test_scoped_patroni_config_reuses_contract_without_mutating_existing_nodes():
    original = copy.deepcopy(ha.NODES)
    bundle = {"api_password": "fixture", "replication_password": "fixture"}
    configured = ha.patroni_config(
        "primary", bundle, nodes=node.NODES, client_ip=node.CLIENT, cluster=node.CLUSTER)
    assert ha.NODES == original
    assert configured["scope"] == node.CLUSTER
    assert configured["postgresql"]["listen"] == "10.74.4.4:5432"
    assert configured["etcd3"]["hosts"] == "10.74.4.4:2379,10.74.4.5:2379,10.74.4.6:2379"
    assert configured["bootstrap"]["dcs"]["synchronous_mode_strict"] is True
    assert configured["postgresql"]["parameters"]["full_page_writes"] == "on"
    assert configured["postgresql"]["remove_data_directory_on_diverged_timelines"] is False
    hba = configured["postgresql"]["pg_hba"]
    assert "hostssl all caldova 10.74.3.4/32 scram-sha-256" in hba
    assert all("10.42." not in rule for rule in hba)


def test_scoped_sync_evidence_requires_approved_standby_and_three_voters():
    statuses = {"primary": {"role": "primary", "state": "running"},
                "standby": {"role": "replica", "state": "running"}}
    config = {"synchronous_mode": True, "synchronous_mode_strict": True, "synchronous_node_count": 1}
    observed = ha.replication_evidence(
        statuses, [["streaming", "sync", "10.74.4.5"]], 3, config, nodes=node.NODES)
    assert (observed["primary_zone"], observed["standby_zone"]) == ("3", "2")
    for rows, voters in (([["streaming", "async", "10.74.4.5"]], 3),
                         ([["streaming", "sync", "10.42.1.5"]], 3),
                         ([["streaming", "sync", "10.74.4.5"]], 2)):
        with pytest.raises(RuntimeError):
            ha.replication_evidence(statuses, rows, voters, config, nodes=node.NODES)


@pytest.mark.parametrize("name", ["primary", "standby"])
def test_fresh_patroni_bootstrap_uses_native_data_configuration_without_changing_shared_adoption(name):
    bundle = {"api_password": "fixture", "replication_password": "fixture"}
    expected = ha.patroni_config(name, bundle, nodes=node.NODES, client_ip=node.CLIENT, cluster=node.CLUSTER)
    original = copy.deepcopy(expected)
    expected["postgresql"].pop("config_dir")
    expected["bootstrap"]["initdb"] = [{"encoding": "UTF8"}, "data-checksums"]
    assert node.fresh_patroni_config(name, bundle) == expected
    assert ha.patroni_config(name, bundle, nodes=node.NODES, client_ip=node.CLIENT, cluster=node.CLUSTER) == original


@pytest.mark.parametrize("retained_data", [False, True])
def test_configuration_location_repair_preserves_data_and_only_restarts_owned_service(
        monkeypatch, tmp_path, retained_data):
    import app
    from app import disks

    monkeypatch.setattr(node, "ROOT", tmp_path)
    directory = tmp_path / "ha"
    directory.mkdir()
    monkeypatch.setattr(node.ha, "DIRECTORY", directory)
    config = ha.patroni_config("primary", {"api_password": "fixture", "replication_password": "fixture"},
                              nodes=node.NODES, client_ip=node.CLIENT, cluster=node.CLUSTER)
    original = copy.deepcopy(config)
    (directory / "patroni.json").write_text(json.dumps(config))
    for stage in ("configure", "start"):
        (tmp_path / (stage + "-result.json")).write_text('{"state":"Succeeded"}')
    monkeypatch.setattr(node, "hardware", lambda name: {})
    monkeypatch.setattr(node.ha, "quorum_health", lambda **kwargs: 3)
    monkeypatch.setattr(disks, "data_disk", lambda controller: "/fixture-lun0")
    verify = MagicMock()
    monkeypatch.setattr(disks, "verify_mount", verify)
    setup = types.SimpleNamespace(write=MagicMock())
    monkeypatch.setattr(app, "ha_bootstrap", setup, raising=False)
    run = MagicMock()
    monkeypatch.setattr(node, "run", run)
    data = tmp_path / "data"
    if retained_data:
        data.mkdir()
        (data / "PG_VERSION").write_text("17")
    original_path = node.Path
    monkeypatch.setattr(node, "Path", lambda path: data if str(path) == "/pgdata/17/main" else original_path(path))
    if retained_data:
        with pytest.raises(RuntimeError, match="no deletion or adoption"):
            node.repair_config_location("primary")
        setup.write.assert_not_called()
        assert (data / "PG_VERSION").read_text() == "17"
        assert run.call_args_list == [((["systemctl", "stop", "caldova-patroni"],), {})]
    else:
        report = node.repair_config_location("primary")
        assert report["dataDeleted"] is False
        assert report["haVerified"] is False
        assert report["configurationDirectory"] == "/pgdata/17/main"
        expected = copy.deepcopy(original)
        expected["postgresql"].pop("config_dir")
        setup.write.assert_called_once_with(directory / "patroni.json", json.dumps(expected),
                                            user="postgres", group="etcd")
        assert json.loads((tmp_path / "patroni-before-config-location.json").read_text()) == original
        assert [call.args[0] for call in run.call_args_list] == [
            ["systemctl", "stop", "caldova-patroni"], ["systemctl", "start", "caldova-patroni"]]
        with pytest.raises(FileExistsError):
            node.repair_config_location("primary")
        assert run.call_count == 2
    verify.assert_called_with("/fixture-lun0")
    assert json.loads((directory / "patroni.json").read_text()) == original


def test_configuration_repair_continuation_does_not_replay_failed_wait_or_original_start(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    monkeypatch.setattr(control.bare, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    control.save("config-path-owner", {"scope": control.link.PREFIX})
    failure = {"scope": control.link.PREFIX, "result": {"value": [
        {"message": "RuntimeError: Original primary start not verified; no replay"}]}}
    control.bare.save("postgres-primary-wait-primary-path-repair-result", failure)
    monkeypatch.setattr(control, "fingerprints", lambda: {})
    monkeypatch.setattr(control, "observe", MagicMock())
    remote = MagicMock(return_value={"state": "Succeeded", "dataDeleted": False,
                                    "configurationDirectory": "/pgdata/17/main"})
    monkeypatch.setattr(control, "remote", remote)
    monkeypatch.setattr(control, "source_script", lambda: "")
    activate = MagicMock()
    monkeypatch.setattr(control, "activate_empty", activate)
    arm = MagicMock()
    control.resume_config_location(arm)
    assert remote.call_args.args[1:3] == ("primary", "repair-config-location")
    activate.assert_called_once_with(arm, primary_already_started=True,
                                     primary_wait_stage="wait-primary-config-location")
    with pytest.raises(FileExistsError):
        control.resume_config_location(arm)
    assert remote.call_count == 1
    assert json.loads(control.bare.path("postgres-primary-wait-primary-path-repair-result").read_text()) == failure


def test_health_extracts_plain_host_address_without_relaxing_replication_guards(monkeypatch):
    import sys

    monkeypatch.setattr(node, "hardware", lambda name: {"node": name})
    statuses = {"primary": {"role": "primary", "state": "running"},
                "standby": {"role": "replica", "state": "running"},
                "config": {"synchronous_mode": True, "synchronous_mode_strict": True,
                           "synchronous_node_count": 1}}
    monkeypatch.setattr(node.ha, "patroni_status", lambda name, path="patroni", **kwargs: (
        statuses["config"] if path == "config" else statuses[name]))
    monkeypatch.setattr(node.ha, "quorum_health", lambda **kwargs: 3)
    sql = MagicMock(side_effect=['[["streaming","sync","10.74.4.5"]]',
                                "170011|f|on|on|on|/pgdata/17/main"])
    monkeypatch.setitem(sys.modules, "app.ha_bootstrap", types.SimpleNamespace(sql=sql))
    report = node.health("primary")
    assert report["ha"]["healthy"] is True
    assert report["ha"]["strict_synchronous"] is True
    assert "host(client_addr)" in sql.call_args_list[0].args[0]
    assert "client_addr::text" not in sql.call_args_list[0].args[0]


def test_health_continuation_checks_existing_pair_without_restarting_it(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    monkeypatch.setattr(control.bare, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    control.save("config-location-owner", {"scope": control.link.PREFIX})
    failure = {"scope": control.link.PREFIX, "result": {"value": [
        {"message": "RuntimeError: Strict synchronous HA did not become ready; inspect original nodes"}]}}
    control.bare.save("postgres-primary-wait-sync-result", failure)
    control.bare.save("postgres-standby-start-result", {"scope": control.link.PREFIX})
    monkeypatch.setattr(control, "fingerprints", lambda: {})
    monkeypatch.setattr(control, "observe", MagicMock())
    health = {"ha": {"healthy": True, "strict_synchronous": True}}
    remote = MagicMock(return_value=health)
    monkeypatch.setattr(control, "remote", remote)
    monkeypatch.setattr(control, "source_script", lambda: "")
    complete = MagicMock()
    monkeypatch.setattr(control, "complete_empty", complete)
    arm = MagicMock()
    control.resume_health_verification(arm)
    assert remote.call_args.args[1:3] == ("primary", "verify-sync-address")
    assert "node.py health --node primary" in remote.call_args.args[3]
    assert "systemctl" not in remote.call_args.args[3]
    complete.assert_called_once_with(arm, health)
    with pytest.raises(FileExistsError):
        control.resume_health_verification(arm)
    assert remote.call_count == 1
    assert json.loads(control.bare.path("postgres-primary-wait-sync-result").read_text()) == failure


@pytest.mark.parametrize("existing", [False, True])
def test_pool_repair_only_populates_original_empty_pool_and_never_restarts_or_recreates_db(
        monkeypatch, tmp_path, existing):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    monkeypatch.setattr(control.bare, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    control.save("empty-database", {"scope": control.link.PREFIX, "report": {"empty": True}})
    failure = {"scope": control.link.PREFIX, "result": {"value": [
        {"message": "Owned PostgreSQL verify-client failed: ConnectionTimeout"}]}}
    control.bare.save("postgres-client-verify-result", failure)
    pool = {"id": control.BACKEND_POOL, "properties": {
        "provisioningState": "Succeeded", "loadBalancerBackendAddresses": [{"name": "unapproved"}] if existing else []}}
    lb = {"properties": {
        "probes": [{"name": "patroni-primary", "properties": {
            "protocol": "Http", "port": 8008, "requestPath": "/primary"}}],
        "frontendIPConfigurations": [{"name": "primary", "properties": {"privateIPAddress": node.FRONTEND}}],
        "loadBalancingRules": [{"name": "postgres", "properties": {"frontendPort": 5432, "backendPort": 5432}}]}}
    monkeypatch.setattr(control, "get", lambda arm, resource: (
        copy.deepcopy(pool) if resource == control.BACKEND_POOL else copy.deepcopy(lb)))
    monkeypatch.setattr(control, "observe", MagicMock())
    remote = MagicMock(return_value={"ha": {"healthy": True}})
    monkeypatch.setattr(control, "remote", remote)
    verify = MagicMock()
    monkeypatch.setattr(control, "verify_client", verify)
    arm = MagicMock()

    def update(method, url, body):
        assert method == "PUT"
        assert url == "https://management.azure.com" + control.BACKEND_POOL + "?api-version=2024-05-01"
        pool["properties"]["loadBalancerBackendAddresses"] = list(reversed(body["properties"]["loadBalancerBackendAddresses"]))
        return pool, {}

    arm.request.side_effect = update
    if existing:
        with pytest.raises(RuntimeError, match="Only the inspected empty"):
            control.repair_backend_pool(arm)
        arm.request.assert_not_called()
        remote.assert_not_called()
        verify.assert_not_called()
    else:
        control.repair_backend_pool(arm)
        assert arm.request.call_count == 1
        actual = arm.request.call_args.args[2]["properties"]["loadBalancerBackendAddresses"]
        assert [value["properties"]["ipAddress"] for value in actual] == ["10.74.4.4", "10.74.4.5"]
        assert all(value["properties"]["virtualNetwork"] == {"id": control.link.VNET} for value in actual)
        assert remote.call_count == 1
        assert remote.call_args.args[1:3] == ("primary", "health-before-pool-repair")
        verify.assert_called_once_with(arm, stage="postgres-client-verify-pool-repair")
        assert control.path("backend-pool-repair-verified").exists()
        with pytest.raises(RuntimeError, match="Only the inspected empty"):
            control.repair_backend_pool(arm)
        assert arm.request.call_count == 1
    assert json.loads(control.bare.path("postgres-client-verify-result").read_text()) == failure


def test_large_secret_bundle_is_authenticated_and_wrapped_for_only_owned_vm():
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    public = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    secret = {"node": "primary", "cluster": node.CLUSTER, "private_key": "test-only" * 1000}
    raw = control.encrypt(secret, public)
    assert "test-only" not in raw
    envelope = json.loads(raw)
    unwrapped = key.decrypt(base64.b64decode(envelope["key"]), padding.OAEP(
        mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
    decrypted = AESGCM(unwrapped).decrypt(
        base64.b64decode(envelope["nonce"]), base64.b64decode(envelope["data"]), node.CLUSTER.encode())
    assert json.loads(decrypted) == secret
    from cryptography.exceptions import InvalidTag
    with pytest.raises(InvalidTag):
        AESGCM(unwrapped).decrypt(base64.b64decode(envelope["nonce"]),
                                 base64.b64decode(envelope["data"]), b"foreign-cluster")


def test_reused_certificate_builder_pins_new_voter_ips_and_excludes_witness_db_secrets():
    from cryptography import x509
    result = certificate_bundles(node.NODES, certificates(), node.CLUSTER)
    for name, value in result.items():
        assert value["cluster"] == node.CLUSTER
        cert = x509.load_pem_x509_certificate(value["node.crt"].encode())
        addresses = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        assert [str(ip) for ip in addresses.get_values_for_type(x509.IPAddress)] == [node.NODES[name]["ip"]]
    assert "db-tls-key" not in result["quorum"]
    assert "replication_password" not in result["quorum"]


def test_deployment_owner_prevents_replay_before_any_azure_call(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    control.save("owner", {"scope": control.link.PREFIX, "state": "Failed"})
    cli = MagicMock()
    monkeypatch.setattr(control.japan, "cli", cli)
    with pytest.raises(RuntimeError, match="never replay"):
        control.require_unattempted()
    cli.assert_not_called()


def test_stale_source_or_compiled_template_blocks_deployment(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    monkeypatch.setattr(control, "require_unattempted", lambda: None)
    monkeypatch.setattr(control, "fingerprints", lambda: {})
    monkeypatch.setattr(control, "baseline", lambda arm: {})
    monkeypatch.setattr(control, "body", lambda: {"properties": {
        "template": {}, "parameters": {"sshPublicKey": {"value": "fixture"}}}})
    control.save("validation", {"scope": control.link.PREFIX, "fingerprints": {},
                               "at": control.time.time(), "context": {},
                               "templateFingerprint": "not-current"})
    arm = MagicMock()
    with pytest.raises(RuntimeError, match="Fresh source"):
        control.deploy(arm)
    arm.deployment.assert_not_called()
    assert not control.path("owner").exists()


def test_provider_validation_reads_actual_top_level_whatif_changes(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    monkeypatch.setattr(control, "require_unattempted", lambda: None)
    monkeypatch.setattr(control, "fingerprints", lambda: {})
    monkeypatch.setattr(control, "baseline", lambda arm: {})
    monkeypatch.setattr(control, "body", lambda: {"properties": {
        "template": {}, "parameters": {"sshPublicKey": {"value": "fixture"}}}})
    monkeypatch.setattr(control.japan, "cli", MagicMock())
    arm = MagicMock()
    arm.deployment.side_effect = [{}, {"status": "Succeeded", "changes": changes()}]
    control.validate(arm)
    assert len(json.loads(control.path("validation").read_text())["changes"]) == 14


def test_async_provider_preview_waits_through_empty_accepted_poll_bodies(monkeypatch):
    arm = control.secure.Arm.__new__(control.secure.Arm)
    terminal = {"status": "Succeeded", "properties": {"changes": changes()}}
    arm.request = MagicMock(side_effect=[
        ({}, {"Location": "https://management.azure.com" + control.link.PREFIX + "/operation"}),
        ({}, {}), ({"status": "Running"}, {}), (terminal, {})])
    monkeypatch.setattr(control.secure.time, "sleep", lambda delay: None)
    assert arm.deployment(control.DEPLOYMENT, "whatIf", {"properties": {}}) == terminal
    assert arm.request.call_count == 4
    assert len(control.preview_changes(terminal)) == 14


def test_prepare_uses_shared_pins_and_world_readable_public_dependencies_only():
    source = (control.ROOT / "tools/bare_postgres_node.py").read_text()
    assert 'exact_package(170011, listing)' in source
    assert 'create_main_cluster = false' in source
    assert 'os.umask(0o022)' in source
    assert 'os.umask(previous_umask)' in source
    assert 'ROOT.chmod(0o755)' in source
    assert 'chmod(0o644)' in source
    assert 'chmod(0o600)' in source
    assert '"mkfs.ext4"' not in source.split("def prepare(")[1].split("def recover_prepare")[0]


def test_sources_and_template_have_no_cloud_identity_blob_or_vault_dependency():
    template = (control.ROOT / control.TEMPLATE).read_text()
    assert "roleAssignments" not in template
    assert "Microsoft.KeyVault" not in template
    assert "Microsoft.Storage" not in template
    assert "publicIPAddresses" not in template
    assert "identity:" not in template
    assert "sourceAddressPrefix: '10.74.3.4/32'" in template
    assert "diskIOPSReadWrite: 10000" in template
    assert "diskMBpsReadWrite: 600" in template
    assert "diskSizeGB: 1024" in template
    assert "caching: 'None'" in template
    assert "disks[i]" not in template
    assert "dependsOn: [disks]" in template
    worker = (control.ROOT / "tools/bare_postgres_node.py").read_text()
    assert "pgbench" not in worker
    assert "initdb" in worker
    assert "DROP DATABASE" not in worker
    assert "CREATE DATABASE caldova_bare" in worker


def test_owned_node_dispatch_rejects_other_vms(monkeypatch):
    command = MagicMock()
    monkeypatch.setattr(control.bare, "command", command)
    with pytest.raises(RuntimeError, match="three approved"):
        control.remote(MagicMock(), "original-korea", "configure", "unsafe")
    command.assert_not_called()


def test_observation_waits_for_policy_updates_without_recreating_owned_vms(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    control.save("owner", {"scope": control.link.PREFIX, "state": "Succeeded"})
    monkeypatch.setattr(control.time, "sleep", lambda delay: None)
    monkeypatch.setattr(control.bare, "benchmark_readiness", lambda: {})
    reads = []
    def get(arm, resource, version="2024-05-01"):
        reads.append(resource)
        for name, target in control.VM.items():
            spec = node.NODES[name]
            if resource == target:
                data = [] if name == "quorum" else [{
                    "lun": 0, "caching": "None", "managedDisk": {
                        "id": control.link.PREFIX + "/providers/Microsoft.Compute/disks/" + spec["vm"] + "-data"}}]
                return {"id": target, "zones": [spec["zone"]], "properties": {
                    "provisioningState": "Updating" if name == "primary" and reads.count(resource) == 1 else "Succeeded",
                    "hardwareProfile": {"vmSize": "Standard_D2s_v5" if name == "quorum" else "Standard_E8s_v6"},
                    "storageProfile": {"diskControllerType": "NVMe", "dataDisks": data,
                                       "osDisk": {"managedDisk": {
                                           "id": control.link.PREFIX + "/providers/Microsoft.Compute/disks/" + spec["vm"] + "-os"}}}}}
            if resource == control.link.NETWORK + "networkInterfaces/" + spec["vm"] + "-nic":
                return {"properties": {"ipConfigurations": [{"properties": {
                    "privateIPAddress": spec["ip"], "subnet": {"id": control.SUBNET}}}]}}
            if resource.endswith(spec["vm"] + "-data"):
                return {"sku": {"name": "PremiumV2_LRS"}, "zones": [spec["zone"]], "properties": {
                    "diskSizeGB": 1024, "diskIOPSReadWrite": 10000, "diskMBpsReadWrite": 600}}
            if resource.endswith(spec["vm"] + "-os"):
                return {"tags": {"Contact": "Bob Ward"}}
        raise AssertionError(resource)
    monkeypatch.setattr(control, "get", get)
    arm = MagicMock()
    control.observe(arm)
    assert reads.count(control.VM["primary"]) == 2
    assert arm.request.call_count == 3
    assert all(call.args[0] == "PATCH" and "/tags/default?" in call.args[1]
               for call in arm.request.call_args_list)
    assert control.path("infrastructure-verified").exists()


def test_remote_envelope_decryption_matches_controller(monkeypatch):
    key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
    public = key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    value = {"node": "quorum", "cluster": node.CLUSTER, "secret": "fixture"}
    payload = control.encrypt(value, public)
    def decrypt(args, *, input, timeout):
        return key.decrypt(input, padding.OAEP(
            mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
    monkeypatch.setattr(node.subprocess, "check_output", decrypt)
    assert node.envelope_decrypt(payload) == value


def test_public_source_bundle_cannot_include_secret_stash():
    script = control.source_script()
    assert "dpapi" not in script
    assert "BEGIN PRIVATE KEY" not in script
    assert set(control.FILES.values()).issubset(set(control.SOURCES) | {"app/__init__.py"})
    assert Path(control.TEMPLATE).name == "korea-orcas-bare-postgres.bicep"


def test_imds_region_is_case_insensitive_but_other_hardware_guards_remain_exact(monkeypatch, tmp_path):
    cpu = tmp_path / "cpuinfo"
    cpu.write_text("vendor_id : GenuineIntel\nmodel name : fixture Intel CPU\n")
    memory = tmp_path / "meminfo"
    memory.write_text("MemTotal: 65850576 kB\n")
    original_path = node.Path
    monkeypatch.setattr(node, "Path", lambda path: (
        cpu if str(path) == "/proc/cpuinfo" else memory if str(path) == "/proc/meminfo" else original_path(path)))
    monkeypatch.setattr(node.os, "cpu_count", lambda: 8)
    metadata = {"subscriptionId": node.SUBSCRIPTION, "resourceGroupName": node.GROUP,
                "name": node.NODES["primary"]["vm"], "zone": "3",
                "location": "KoreaCentral", "vmSize": "Standard_E8s_v6"}
    opener = MagicMock()
    opener.open.side_effect = lambda *a, **kw: io.BytesIO(json.dumps(metadata).encode())
    monkeypatch.setattr(node.urllib.request, "build_opener", lambda *a: opener)
    assert node.hardware("primary")["cpus"] == 8
    metadata["location"] = "CentralUS"
    with pytest.raises(RuntimeError, match="hardware/scope"):
        node.hardware("primary")


def test_pre_native_case_recovery_preserves_original_failure_and_never_replaces_key(monkeypatch, tmp_path):
    monkeypatch.setattr(node, "ROOT", tmp_path)
    monkeypatch.setattr(node.ha, "DIRECTORY", tmp_path / "ha")
    original = {"node": "primary", "state": "Failed", "errorType": "RuntimeError"}
    (tmp_path / "prepare-result.json").write_text(json.dumps(original))
    monkeypatch.setattr(node, "hardware", lambda name: {})
    prepare = MagicMock()
    monkeypatch.setattr(node, "prepare", prepare)
    node.recover_prepare("primary")
    prepare.assert_called_once_with("primary", "prepare-case-recovery")
    assert json.loads((tmp_path / "prepare-result.json").read_text()) == original
    prepare.reset_mock()
    (tmp_path / "transport.pem").write_text("private-test-key")
    with pytest.raises(RuntimeError, match="restricted"):
        node.recover_prepare("primary")
    prepare.assert_not_called()


def test_downstream_readiness_prefers_completed_recovery_without_rewriting_original(monkeypatch, tmp_path):
    monkeypatch.setattr(node, "ROOT", tmp_path)
    failed = {"state": "Failed", "node": "primary", "errorType": "RuntimeError"}
    succeeded = {"state": "Succeeded", "node": "primary"}
    for stage, recovery in (("prepare", "prepare-case-recovery"), ("configure", "configure-ready-recovery")):
        (tmp_path / (stage + "-result.json")).write_text(json.dumps(failed))
        assert node.phase_result(stage) == failed
        (tmp_path / (recovery + "-result.json")).write_text(json.dumps(succeeded))
        assert node.phase_result(stage) == succeeded
        assert json.loads((tmp_path / (stage + "-result.json")).read_text()) == failed


@pytest.mark.parametrize("foreign", [False, True])
def test_configure_never_formats_existing_data_or_accepts_foreign_bundle(monkeypatch, tmp_path, foreign):
    import app
    from app import disks

    monkeypatch.setattr(node, "ROOT", tmp_path)
    (tmp_path / "prepare-result.json").write_text('{"state":"Succeeded"}')
    monkeypatch.setattr(node, "hardware", lambda name: {})
    monkeypatch.setattr(node, "envelope_decrypt", lambda value: {
        "node": "primary", "cluster": "foreign" if foreign else node.CLUSTER})
    setup = types.SimpleNamespace(prepare=MagicMock())
    monkeypatch.setattr(app, "ha_bootstrap", setup, raising=False)
    monkeypatch.setattr(disks, "data_disk", lambda controller: "/fixture-lun0")
    check = MagicMock(return_value=types.SimpleNamespace(returncode=0, stdout="ext4"))
    monkeypatch.setattr(node.subprocess, "run", check)
    with pytest.raises(RuntimeError, match="crosses scope" if foreign else "new blank"):
        node.configure("primary", "ciphertext")
    setup.prepare.assert_not_called()
    assert check.call_count == (0 if foreign else 1)
    assert not (tmp_path / "node-bundle.json").exists()


@pytest.mark.parametrize("peer,tls,tables,valid", [
    (node.FRONTEND, True, 0, True), ("52.1.1.1", True, 0, False),
    (node.FRONTEND, False, 0, False), (node.FRONTEND, True, 1, False),
])
def test_client_verification_requires_exact_private_full_tls_writer_and_empty_db(
        monkeypatch, tmp_path, peer, tls, tables, valid):
    import psycopg

    original_path = node.Path
    monkeypatch.setattr(node, "Path", lambda path: (
        tmp_path / "public-ca.crt" if str(path) == "/opt/caldova-bare/postgres-ca.crt"
        else original_path(path)))
    monkeypatch.setattr(node.socket, "getaddrinfo", lambda *a, **kw: [(None, None, None, None, (node.FRONTEND, 5432))])
    monkeypatch.setattr(node.subprocess, "check_output", lambda *a, **kw: b"test-only-secret")
    monkeypatch.setattr(node.os, "dup", lambda value: value)
    network = MagicMock()
    network.getpeername.return_value = (peer, 5432)
    network.getsockname.return_value = (node.CLIENT, 1234)
    factory = MagicMock()
    factory.return_value.__enter__.return_value = network
    monkeypatch.setattr(node.socket, "socket", factory)
    connection = MagicMock()
    connection.pgconn.ssl_in_use = tls
    connection.execute.return_value.fetchone.side_effect = [
        (170011, False, "on", "on", "on", node.DATABASE, "caldova"), (tables,)]
    connect = MagicMock()
    connect.return_value.__enter__.return_value = connection
    monkeypatch.setattr(psycopg, "connect", connect)
    value = json.dumps({"node": "client", "cluster": node.CLUSTER,
                        "credential": base64.b64encode(b"ciphertext").decode(), "db-tls-ca": "public-ca"})
    if valid:
        assert node.verify_client(value)["empty"] is True
        assert connect.call_args.kwargs["sslmode"] == "verify-full"
        assert connect.call_args.kwargs["host"] == node.HOST
        assert "test-only-secret" not in value
    else:
        with pytest.raises(RuntimeError):
            node.verify_client(value)
