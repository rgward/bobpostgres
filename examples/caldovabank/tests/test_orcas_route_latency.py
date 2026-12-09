import copy
from contextlib import nullcontext
import json
import time
from unittest.mock import MagicMock

import psycopg
import pytest

from tools import orcas_route_latency as control, route_latency_probe as probe


CONTEXT = {"privateAddress": "10.74.1.4", "publicAddress": "52.141.3.8"}


def test_snapshot_preserves_cluster_contract_without_copying_provisioning_state():
    root = {"tags": {"owner": "original"}, "properties": {
        "network": {"publicAccess": "Disabled"}, "creationMode": "Create",
        "readWritePool": {"designatedPoolResourceId": "same"}, "state": "Ready",
        "provisioningState": "Succeeded"}}
    before = copy.deepcopy(root)
    result = control.snapshot(root)
    assert "provisioningState" not in result["properties"]
    assert result["properties"]["readWritePool"] == root["properties"]["readWritePool"]
    result["properties"]["network"]["publicAccess"] = "Enabled"
    assert root == before


def changes(stage):
    if stage == "client":
        return [{"resourceId": control.CLIENT, "changeType": "Create"}]
    return [{"resourceId": control.link.CLUSTER_ID, "changeType": "Modify", "delta": [{
        "path": "properties.network.publicAccess", "propertyChangeType": "Modify",
        "before": "Disabled" if stage == "open" else "Enabled",
        "after": "Enabled" if stage == "open" else "Disabled"}]}] + (
        [{"resourceId": control.RULE, "changeType": "Create"}] if stage == "open" else [])


@pytest.mark.parametrize("stage", ["open", "client", "close"])
def test_preview_only_accepts_exact_approved_mutations(stage):
    control.check_changes(changes(stage), stage)
    for changed in ([], changes(stage) * 2, [{
        "resourceId": control.CLIENT.replace(control.link.GROUP, "caldovabank-krc-rg"),
        "changeType": "Ignore"}], [{
        **changes(stage)[0], "changeType": "Delete"}]):
        with pytest.raises(RuntimeError):
            control.check_changes(changed, stage)
    if stage != "client":
        changed = changes(stage)
        changed[0]["delta"].append({"path": "tags.other", "propertyChangeType": "Create", "after": "x"})
        with pytest.raises(RuntimeError, match="more than"):
            control.check_changes(changed, stage)
        changed = changes(stage)
        changed[0]["delta"][0]["before"] = "unexpected"
        with pytest.raises(RuntimeError):
            control.check_changes(changed, stage)


def complete_logs():
    blocks, samples = [], {"private": [], "public": []}
    for pair in range(20):
        order = ("public", "private") if pair % 2 == 0 else ("private", "public")
        for position, route in enumerate(order):
            values = list(range(1, 1001))
            samples[route].extend(values)
            blocks.append(probe.BLOCK + json.dumps({
                "pair": pair, "position": position, "route": route, "durationsNs": values}))
    report = {"host": probe.HOST, "discoveryHost": probe.DISCOVERY_HOST, "pairs": 20, "queriesPerRoute": 20000,
              "measurementSeconds": 20, "database": "postgres", "user": "caldovaadmin",
              "serverVersionNum": 170011, "transactionReadOnly": "on", "inRecovery": False,
              "identities": {route: {
                  "peerAddress": CONTEXT[route + "Address"], "sourceAddress": "10.74.2.4",
                  "sslmode": "verify-full", "certificateVerified": True, "postmasterStart": "same"}
                  for route in samples},
              "latency": {route: probe.distribution(values) for route, values in samples.items()}}
    return blocks, report


def test_complete_raw_samples_and_exact_recomputed_distributions_required():
    blocks, report = complete_logs()
    summary = probe.FINAL + json.dumps(report)
    assert control.parse_logs("\n".join([*blocks, summary]), CONTEXT) == report
    for content in (summary, "\n".join([*blocks[:-1], summary]),
                    "\n".join([*blocks[1:], blocks[0], summary]),
                    "\n".join([*blocks, summary, summary])):
        with pytest.raises(RuntimeError):
            control.parse_logs(content, CONTEXT)
    report["latency"]["private"]["p95Ms"] += 1
    with pytest.raises(RuntimeError, match="latency"):
        control.parse_logs("\n".join([*blocks, probe.FINAL + json.dumps(report)]), CONTEXT)


def test_live_log_partial_line_is_not_treated_as_a_complete_sample_block():
    blocks, _ = complete_logs()
    assert control.parse_logs(blocks[0][:100], CONTEXT, complete=False) == (0, 0)
    assert control.parse_logs(blocks[0] + "\n" + blocks[1][:100],
                              CONTEXT, complete=False) == (1, 0)


@pytest.mark.parametrize("key,value", [
    ("serverVersionNum", 170012), ("transactionReadOnly", "off"),
    ("measurementSeconds", 181), ("measurementSeconds", 0), ("host", control.link.GENERATED_HOST),
])
def test_wrong_target_or_measurement_limit_fails(key, value):
    blocks, report = complete_logs()
    report[key] = value
    with pytest.raises(RuntimeError):
        control.parse_logs("\n".join([*blocks, probe.FINAL + json.dumps(report)]), CONTEXT)


@pytest.mark.parametrize("key,value", [
    ("peerAddress", "1.1.1.1"), ("sourceAddress", "10.42.2.4"),
    ("sslmode", "require"), ("certificateVerified", False), ("postmasterStart", "different"),
])
def test_both_route_socket_tls_and_same_writer_required(key, value):
    blocks, report = complete_logs()
    report["identities"]["public"][key] = value
    with pytest.raises(RuntimeError):
        control.parse_logs("\n".join([*blocks, probe.FINAL + json.dumps(report)]), CONTEXT)


@pytest.mark.parametrize("samples", [[], [False], [True], [-1], [1.5], [0]])
def test_invalid_samples_never_produce_a_distribution(samples):
    with pytest.raises(RuntimeError):
        probe.distribution(samples)


def worker(monkeypatch, tmp_path):
    monkeypatch.setattr(probe, "measurement_budget", nullcontext)
    monkeypatch.setattr(probe.socket, "getaddrinfo", lambda *args, **kwargs: [
        (None, None, None, None, ("10.74.1.4", 5432))])
    root = tmp_path / "ca.pem"
    root.write_text("test-only")
    monkeypatch.setattr(probe.ssl, "get_default_verify_paths", lambda: MagicMock(cafile=str(root)))
    monkeypatch.setattr(probe.os, "dup", lambda value: value)
    sockets = []
    for route in ("private", "public"):
        sock = MagicMock()
        sock.__enter__.return_value = sock
        sock.getpeername.return_value = (CONTEXT[route + "Address"], 5432)
        sock.getsockname.return_value = ("10.74.2.4", 1234)
        sockets.append(sock)
    monkeypatch.setattr(probe.socket, "socket", MagicMock(side_effect=sockets))

    class Connection:
        def __init__(self):
            self.pgconn = MagicMock(ssl_in_use=True, socket=123)
            self.queries = []
            self.row = None

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def execute(self, query):
            self.queries.append(query)
            self.row = ((1,) if query == "SELECT 1" else
                        ("postgres", "caldovaadmin", 170011, "on", False, "same"))
            return self

        def fetchone(self):
            return self.row

    connections = [Connection(), Connection()]
    driver = MagicMock(Error=psycopg.Error)
    driver.connect.side_effect = connections
    return driver, connections


def test_hard_measurement_timer_interrupts_and_is_disarmed(monkeypatch):
    signals = MagicMock(SIGALRM=14, ITIMER_REAL=0)
    monkeypatch.setattr(probe, "signal", signals)
    with pytest.raises(TimeoutError):
        with probe.measurement_budget():
            signals.signal.call_args_list[0].args[1](14, None)
    assert [call.args for call in signals.setitimer.call_args_list] == [(0, 180), (0, 0)]


def test_worker_executes_exact_40000_selects_over_verified_same_host(monkeypatch, tmp_path, capsys):
    driver, connections = worker(monkeypatch, tmp_path)
    report = probe.measure(driver, "test-secret", CONTEXT["privateAddress"], CONTEXT["publicAddress"])
    content = capsys.readouterr().out + probe.FINAL + json.dumps(report)
    assert control.parse_logs(content, CONTEXT) == report
    for connection in connections:
        assert connection.queries.count("SELECT 1") == 20000
        assert connection.queries[0:2] == ["BEGIN READ ONLY", "SET LOCAL statement_timeout = '15s'"]
        assert connection.queries[-1] == "ROLLBACK"
    for index, call in enumerate(driver.connect.call_args_list):
        assert call.kwargs["host"] == probe.HOST
        assert call.kwargs["hostaddr"] == list(CONTEXT.values())[index]
        assert call.kwargs["prepare_threshold"] is None
        assert call.kwargs["sslmode"] == "verify-full"
        assert call.kwargs["autocommit"] is True
    assert "test-secret" not in content


def test_tls_host_and_service_discovery_name_are_distinct_but_both_verified():
    assert probe.HOST == control.link.HOST
    assert probe.DISCOVERY_HOST == control.link.GENERATED_HOST


def test_tls_repair_allows_only_owned_client_modify(monkeypatch):
    monkeypatch.setattr(control, "TLS_REPAIR", True)
    control.check_changes([{"resourceId": control.CLIENT, "changeType": "Modify"}], "client")
    with pytest.raises(RuntimeError):
        control.check_changes([{"resourceId": control.CLIENT, "changeType": "Create"}], "client")


@pytest.mark.parametrize("measured,changed_state", [(False, False), (True, False), (False, True)])
def test_tls_repair_requires_exact_inspected_unmeasured_failure_and_completed_tls_proof(
        monkeypatch, tmp_path, measured, changed_state):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    control.save("owner", {"scope": control.link.PREFIX, "restored": True,
                           "operations": {"open": {"state": "Succeeded"}}, "ruleDeleteSubmitted": True})
    monkeypatch.setattr(control, "CONTINUATION", True)
    control.save("owner", {"scope": control.link.PREFIX, "restored": True, "context": CONTEXT,
                           "operations": {"client": {"state": "Succeeded"}}})
    state = {"state": "Terminated", "exitCode": 0, "startTime": "original"}
    control.save("tls-result", {"scope": control.link.PREFIX, "state": state,
                               "privateOnlyBaselineUnchanged": True, "content": "CALDOVA_ROUTE_TLS=" +
                               json.dumps([{"host": control.link.GENERATED_HOST,
                                            "certificateVerified": False, "verifyCode": 62},
                                           {"host": control.link.HOST, "certificateVerified": True,
                                            "peerAddress": CONTEXT["privateAddress"]}])})
    control.save("raw", {"content": probe.BLOCK if measured else "Original premeasurement SQL failure"})
    monkeypatch.setattr(control, "TLS_REPAIR", True)
    monkeypatch.setattr(control.japan, "cli", lambda args: [control.CLIENT])
    monkeypatch.setattr(control.link, "get", lambda *args: {
        "id": control.CLIENT, "properties": {"containers": [{"properties": {
            "instanceView": {"currentState": {**state, "startTime": "changed"} if changed_state else state}}}]}})
    if measured or changed_state:
        with pytest.raises(RuntimeError, match="unchanged closed"):
            control.require_unattempted()
    else:
        control.require_unattempted()


def test_worker_deadline_prevents_more_queries(monkeypatch, tmp_path):
    driver, connections = worker(monkeypatch, tmp_path)
    monkeypatch.setattr(probe.time, "monotonic", MagicMock(side_effect=[0, 181]))
    with pytest.raises(TimeoutError):
        probe.measure(driver, "test-secret", CONTEXT["privateAddress"], CONTEXT["publicAddress"])
    assert all("SELECT 1" not in connection.queries for connection in connections)


def test_worker_rejects_dns_mismatch_before_connect(monkeypatch):
    monkeypatch.setattr(probe.socket, "getaddrinfo", lambda *args, **kwargs: [
        (None, None, None, None, ("52.141.3.8", 5432))])
    driver = MagicMock()
    with pytest.raises(RuntimeError, match="DNS"):
        probe.measure(driver, "test-secret", CONTEXT["privateAddress"], CONTEXT["publicAddress"])
    driver.connect.assert_not_called()


def test_validate_uses_full_payloads_and_never_retains_secure_parameters(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    monkeypatch.setattr(control, "require_unattempted", lambda: None)
    monkeypatch.setattr(control, "fingerprints", lambda: {"test": "source"})
    monkeypatch.setattr(control, "inspect", lambda public: CONTEXT)
    monkeypatch.setattr(control, "compile_templates", lambda: None)
    monkeypatch.setattr(control, "templates", lambda: {"control": {}, "client": {}})
    monkeypatch.setattr(control, "control_body", lambda *args: {"properties": {"template": {}}})
    monkeypatch.setattr(control, "client_body", lambda *args: {
        "properties": {"template": {}, "parameters": {"password": {"value": "test-secret"}}}})
    context = {**CONTEXT, "baseline": {}}
    monkeypatch.setattr(control, "inspect", lambda public: context)
    arm = MagicMock()

    def deployment(stage, operation, payload):
        if operation == "whatIf":
            assert payload["properties"]["whatIfSettings"]["resultFormat"] == "FullResourcePayloads"
            return {"properties": {"changes": changes(stage.removeprefix("route-"))}}
        return {}

    arm.deployment.side_effect = deployment
    control.validate(arm)
    assert "test-secret" not in control.path("validation").read_text()


def test_run_failure_still_attempts_private_restoration(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    monkeypatch.setattr(control, "require_unattempted", lambda: None)
    monkeypatch.setattr(control, "fingerprints", lambda: {})
    monkeypatch.setattr(control, "inspect", lambda public: CONTEXT)
    monkeypatch.setattr(control, "templates", lambda: {"control": {}, "client": {}})
    monkeypatch.setattr(control, "preview", lambda *args: None)
    monkeypatch.setattr(control, "control_body", lambda *args: {})
    context = {**CONTEXT, "baseline": {}}
    monkeypatch.setattr(control, "inspect", lambda public: context)
    control.save("validation", {"scope": control.link.PREFIX, "at": time.time(),
                               "fingerprints": {}, "context": context,
                               "controlTemplate": {}, "clientTemplate": {},
                               "templateFingerprints": control.template_fingerprints(
                                   {"control": {}, "client": {}})})
    monkeypatch.setattr(control, "deploy", MagicMock(side_effect=RuntimeError("test open failure")))
    restore = MagicMock()
    monkeypatch.setattr(control, "restore", restore)
    with pytest.raises(RuntimeError, match="test open failure"):
        control.run(MagicMock())
    restore.assert_called_once()
    assert not control.path("verified").exists()
    assert control.path("owner").exists()


def test_compiled_template_tamper_blocks_before_any_mutation(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    monkeypatch.setattr(control, "require_unattempted", lambda: None)
    monkeypatch.setattr(control, "fingerprints", lambda: {})
    monkeypatch.setattr(control, "inspect", lambda public: CONTEXT)
    monkeypatch.setattr(control, "templates", lambda: {"control": {"tampered": True}, "client": {}})
    control.save("validation", {"scope": control.link.PREFIX, "at": time.time(),
                               "fingerprints": {}, "context": CONTEXT,
                               "controlTemplate": {}, "clientTemplate": {},
                               "templateFingerprints": control.template_fingerprints(
                                   {"control": {}, "client": {}})})
    arm = MagicMock()
    with pytest.raises(RuntimeError, match="Compiled"):
        control.run(arm)
    arm.deployment.assert_not_called()
    assert not control.path("owner").exists()


def test_original_operation_cannot_be_replayed(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    arm = MagicMock()
    owner = {"operations": {"open": {"submittedAt": time.time()}}}
    with pytest.raises(RuntimeError, match="already submitted"):
        control.deploy(arm, owner, "open", {})
    arm.deployment.assert_not_called()


def test_restoration_only_disables_public_and_deletes_exact_owned_rule(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    original = {"tags": {}, "properties": {"network": {"publicAccess": "Enabled"}}}
    disabled = copy.deepcopy(original)
    disabled["properties"]["network"]["publicAccess"] = "Disabled"
    monkeypatch.setattr(control.link, "get", MagicMock(side_effect=[original, disabled]))
    rule = {"id": control.RULE, "properties": {"startIpAddress": control.NAT, "endIpAddress": control.NAT}}
    monkeypatch.setattr(control, "rules", MagicMock(side_effect=[[rule], [], []]))
    preview = MagicMock()
    deploy = MagicMock()
    monkeypatch.setattr(control, "preview", preview)
    monkeypatch.setattr(control, "deploy", deploy)
    owner = {"scope": control.link.PREFIX, "controlTemplate": {}, "templateFingerprints":
             control.template_fingerprints({"control": {}})}
    arm = MagicMock()
    control.restore(arm, owner)
    payload = deploy.call_args.args[3]
    assert payload["properties"]["parameters"]["enablePublic"]["value"] is False
    assert payload["properties"]["parameters"]["clusterProperties"]["value"] == original["properties"]
    arm.request.assert_called_once_with(
        "DELETE", "https://management.azure.com" + control.RULE + "?api-version=2026-10-01-preview")
    assert owner["restored"] is True


def test_foreign_owner_cannot_close_anything():
    arm = MagicMock()
    with pytest.raises(RuntimeError, match="ownership"):
        control.restore(arm, {"scope": "other"})
    arm.request.assert_not_called()


def test_collector_preserves_complete_live_logs_when_stopped_logs_are_truncated(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    blocks, report = complete_logs()
    full = "\n".join([*blocks, probe.FINAL + json.dumps(report)]) + "\n"

    def client(state):
        return {"id": control.CLIENT, "properties": {
            "restartPolicy": "Never", "ipAddress": {"type": "Private"},
            "subnetIds": [{"id": control.link.VNET + "/subnets/probe"}],
            "containers": [{"name": "latency", "properties": {
                "resources": {"requests": {"cpu": 1.0, "memoryInGB": 2.0}},
                "instanceView": {"currentState": {"state": state, "exitCode": 0}}}}]}}

    monkeypatch.setattr(control.link, "get", MagicMock(side_effect=[
        client("Running"), {"content": full}, client("Terminated"), {"content": full[-16000:]}]))
    monkeypatch.setattr(control.secure, "password", lambda: "test-secret")
    monkeypatch.setattr(control.time, "sleep", lambda delay: None)
    assert control.collect(CONTEXT) == report
    assert json.loads(control.path("raw").read_text())["content"] == full


def test_continuation_keeps_original_evidence_and_names_separate(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    original = control.path("owner")
    monkeypatch.setattr(control, "CONTINUATION", True)
    assert control.path("owner") != original
    assert control.deployment_stage("client") == "route-continuation-client"


@pytest.mark.parametrize("restored,operations", [
    (False, {"open": {"state": "Succeeded"}}),
    (True, {"open": {"state": "Succeeded"}, "client": {"state": "Succeeded"}}),
    (True, {"open": {"state": "Failed"}}),
])
def test_continuation_refuses_unclosed_or_previously_measured_original(
        monkeypatch, tmp_path, restored, operations):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    control.save("owner", {"scope": control.link.PREFIX, "restored": restored,
                           "operations": operations, "ruleDeleteSubmitted": True})
    monkeypatch.setattr(control, "CONTINUATION", True)
    monkeypatch.setattr(control.japan, "cli", lambda args: [])
    with pytest.raises(RuntimeError, match="closed original"):
        control.require_unattempted()


def test_documented_patch_updates_only_public_access_and_polls_real_flag(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    rule = {"id": control.RULE, "properties": {"startIpAddress": control.NAT, "endIpAddress": control.NAT}}
    monkeypatch.setattr(control, "rules", lambda: [rule])
    operation = "https://management.azure.com/subscriptions/" + control.link.SUBSCRIPTION + "/op"
    arm = MagicMock()
    arm.request.side_effect = [({}, {"Azure-AsyncOperation": operation}),
                               ({"status": "Running"}, {}), ({"status": "Succeeded"}, {})]
    monkeypatch.setattr(control.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(control.link, "get", lambda *args: {"properties": {
        "network": {"publicAccess": "Enabled"}, "state": "Ready", "provisioningState": "Succeeded"}})
    owner = {"operations": {}}
    control.update_public_access(arm, owner, True)
    assert arm.request.call_args_list[0].args == (
        "PATCH", "https://management.azure.com" + control.link.CLUSTER_ID + "?api-version=2026-10-01-preview",
        {"properties": {"network": {"publicAccess": "Enabled"}}})
    assert owner["operations"]["patch-open"]["terminal"] is True
    assert owner["operations"]["patch-open"]["state"] == "Succeeded"
    with pytest.raises(RuntimeError, match="already submitted"):
        control.update_public_access(arm, owner, True)
    assert len(arm.request.call_args_list) == 3


def test_enabling_patch_requires_exact_nat_rule_first(monkeypatch):
    monkeypatch.setattr(control, "rules", lambda: [])
    arm = MagicMock()
    with pytest.raises(RuntimeError, match="NAT"):
        control.update_public_access(arm, {"operations": {}}, True)
    arm.request.assert_not_called()


def test_uncertain_enabling_update_prevents_false_restoration(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    owner = {"scope": control.link.PREFIX, "controlTemplate": {},
             "templateFingerprints": control.template_fingerprints({"control": {}}),
             "operations": {"patch-open": {"submittedAt": time.time()}}}
    arm = MagicMock()
    with pytest.raises(RuntimeError, match="uncertain"):
        control.restore(arm, owner)
    assert not owner.get("restored")
    arm.request.assert_not_called()


def test_continuation_closure_uses_minimal_disabling_patch(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    enabled = {"properties": {"network": {"publicAccess": "Enabled"}}}
    disabled = {"properties": {"network": {"publicAccess": "Disabled"}}}
    monkeypatch.setattr(control.link, "get", MagicMock(side_effect=[enabled, disabled]))
    monkeypatch.setattr(control, "rules", lambda: [])
    patch = MagicMock()
    monkeypatch.setattr(control, "update_public_access", patch)
    preview = MagicMock()
    monkeypatch.setattr(control, "preview", preview)
    owner = {"scope": control.link.PREFIX, "patchNetwork": True, "controlTemplate": {},
             "templateFingerprints": control.template_fingerprints({"control": {}}),
             "operations": {"patch-open": {"terminal": True, "state": "Succeeded"}}}
    arm = MagicMock()
    control.restore(arm, owner)
    patch.assert_called_once_with(arm, owner, False)
    preview.assert_not_called()
    assert owner["restored"] is True


def test_tls_diagnostic_only_modifies_failed_client_without_secrets_or_public_toggle(
        monkeypatch, tmp_path):
    source_root = control.ROOT
    monkeypatch.setattr(control, "ROOT", tmp_path)
    monkeypatch.setattr(control, "CONTINUATION", True)
    (tmp_path / ".azure").mkdir()
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / "private_link_probe.py").write_text(
        (source_root / "tools" / "private_link_probe.py").read_text())
    control.save("owner", {"scope": control.link.PREFIX, "restored": True, "context": CONTEXT})
    control.save("raw", {"content": "Route SQL failed: OperationalError; SQLSTATE=None"})
    monkeypatch.setattr(control, "inspect", lambda public: CONTEXT)
    monkeypatch.setattr(control.link, "get", lambda *args: {
        "id": control.CLIENT, "properties": {"containers": [{"properties": {
            "instanceView": {"currentState": {"state": "Terminated", "exitCode": 1}}}}]}})
    monkeypatch.setattr(control, "templates", lambda: {"client": {
        "parameters": {"administratorPassword": {"type": "secureString"}},
        "resources": [{"properties": {"containers": [{"properties": {
            "environmentVariables": [{"name": "SQL_PROBE_PASSWORD", "secureValue": "test-secret"}]}}]}}]}})
    arm = MagicMock()
    arm.deployment.side_effect = [{}, {"properties": {"changes": [
        {"resourceId": control.CLIENT, "changeType": "Modify"}]}}]
    control.diagnose_tls(arm)
    template = arm.deployment.call_args_list[0].args[2]["properties"]["template"]
    container = template["resources"][0]["properties"]["containers"][0]["properties"]
    assert template["parameters"] == {}
    assert container["environmentVariables"] == []
    assert "test-secret" not in json.dumps(template)
    assert "CERT_NONE" not in container["command"][3]
    assert not control.path("tls-owner").exists()
    arm.request.assert_not_called()


def test_tls_diagnostic_refuses_unclosed_network(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    monkeypatch.setattr(control, "CONTINUATION", True)
    (tmp_path / ".azure").mkdir()
    control.save("owner", {"scope": control.link.PREFIX, "restored": False})
    arm = MagicMock()
    with pytest.raises(RuntimeError, match="closed continuation"):
        control.diagnose_tls(arm)
    arm.deployment.assert_not_called()
