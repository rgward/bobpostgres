import copy
import hashlib
import io
import json
import os
import time
import urllib.error
from unittest.mock import MagicMock

import psycopg
import pytest

from tools import orcas_private_sql as control, private_sql_probe as client


def changes(stage):
    return [{"resourceId": control.AUTH if stage == "auth" else control.CLIENT,
             "changeType": "Create" if stage == "sql" else "Modify"}]


@pytest.mark.parametrize("stage", ["auth", "sql", "sql-repair"])
def test_exact_stage_scope_is_mandatory(stage):
    control.check_changes(changes(stage), stage)
    for kind in ("Delete", "Deploy", "NoChange", "Ignore", "Modify" if stage == "sql" else "Create"):
        changed = changes(stage)
        changed[0]["changeType"] = kind
        with pytest.raises(RuntimeError):
            control.check_changes(changed, stage)
    for changed in ([], None, changes(stage) * 2, [{
        "resourceId": control.link.CLUSTER_ID, "changeType": "Modify"
    }], [{
        "resourceId": control.CLIENT.replace(control.link.GROUP, "caldovabank-krc-rg"),
        "changeType": "Ignore",
    }]):
        with pytest.raises(RuntimeError):
            control.check_changes(changed, stage)


@pytest.mark.skipif(os.name != "nt", reason="Windows user DPAPI proof")
def test_dpapi_roundtrip_and_persistent_no_rotation(monkeypatch, tmp_path):
    plaintext = b"unit-test-only-not-a-real-credential"
    encrypted = control.crypt(plaintext, True)
    assert plaintext not in encrypted
    assert control.crypt(encrypted, False) == plaintext
    target = tmp_path / "secret.dpapi"
    monkeypatch.setattr(control, "credential_path", lambda: target)
    with pytest.raises(RuntimeError, match="missing"):
        control.password()
    value = control.password(create=True)
    assert value.encode() not in target.read_bytes()
    assert control.password() == value
    assert control.password(create=True) == value


def test_body_uses_only_secure_parameter_memory_and_bound_address(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / "dist").mkdir()
    (tmp_path / "dist/korea-orcas-private-sql.json").write_text(json.dumps({
        "parameters": {"administratorPassword": {"type": "secureString"}}, "resources": []}))
    target = tmp_path / "credential"
    target.write_bytes(b"encrypted-test-data")
    monkeypatch.setattr(control, "credential_path", lambda: target)
    monkeypatch.setattr(control, "crypt", lambda data, protect: b"test-secret")
    values = {"writerAddress": "10.74.1.4",
              "credentialFingerprint": hashlib.sha256(target.read_bytes()).hexdigest()}
    payload = control.body("sql", values)
    assert payload["properties"]["parameters"]["administratorPassword"]["value"] == "test-secret"
    assert payload["properties"]["parameters"]["writerAddress"]["value"] == "10.74.1.4"
    assert "test-secret" not in (tmp_path / "dist/korea-orcas-private-sql.json").read_text()
    target.write_bytes(b"changed")
    with pytest.raises(RuntimeError, match="changed"):
        control.body("sql", values)


def report():
    return {"host": control.link.HOST, "resolvedAddresses": ["10.74.1.4"],
            "peerAddress": "10.74.1.4", "sourceAddress": "10.74.2.5", "sslmode": "verify-full",
            "certificateVerified": True, "sqlConnectivity": "verified", "selectOne": 1,
            "database": "postgres", "user": "caldovaadmin", "serverVersionNum": 170011,
            "serverVersion": "17.11", "transactionReadOnly": "on", "inRecovery": False}


def test_report_requires_exact_sql_identity_version_and_private_tls():
    value = report()
    assert control.verify_report(client.MARKER + json.dumps(value), "10.74.1.4") == value
    for key, changed in (("database", "other"), ("user", "other"), ("selectOne", 0),
                         ("serverVersionNum", 160011), ("transactionReadOnly", "off"),
                         ("inRecovery", True), ("peerAddress", "4.230.137.101"),
                         ("sourceAddress", "10.42.2.4"), ("sslmode", "require"),
                         ("certificateVerified", False)):
        with pytest.raises(RuntimeError):
            control.verify_report(client.MARKER + json.dumps({**value, key: changed}), "10.74.1.4")
    for content in ("", "noise", (client.MARKER + json.dumps(value) + "\n") * 2):
        with pytest.raises(RuntimeError):
            control.verify_report(content, "10.74.1.4")


def test_sql_uses_read_only_transaction_full_verification_and_no_data_writes(monkeypatch, tmp_path):
    monkeypatch.setattr(client.socket, "getaddrinfo", lambda *args, **kwargs: [
        (None, None, None, None, ("10.74.1.4", 5432))])
    root = tmp_path / "ca.pem"
    root.write_text("test-only")
    monkeypatch.setattr(client.ssl, "get_default_verify_paths", lambda: MagicMock(cafile=str(root)))
    driver = MagicMock(Error=psycopg.Error)
    connection = driver.connect.return_value.__enter__.return_value
    connection.pgconn.ssl_in_use = True
    connection.pgconn.socket = 123
    connection.execute.return_value.fetchone.return_value = (1, "postgres", "caldovaadmin", 170011,
                                                            "17.11", "on", False)
    monkeypatch.setattr(client.os, "dup", lambda value: 456)
    sock = MagicMock()
    sock.getpeername.return_value = ("10.74.1.4", 5432)
    sock.getsockname.return_value = ("10.74.2.5", 12345)
    factory = MagicMock()
    factory.return_value.__enter__.return_value = sock
    monkeypatch.setattr(client.socket, "socket", factory)
    assert client.run(driver, "test-secret", control.link.HOST, "10.74.1.4") == report()
    params = driver.connect.call_args.kwargs
    assert params["sslmode"] == "verify-full" and params["sslrootcert"] == str(root)
    assert params["host"] == control.link.HOST and params["hostaddr"] == "10.74.1.4"
    assert [call.args[0] for call in connection.execute.call_args_list] == [
        "BEGIN READ ONLY", "SET LOCAL statement_timeout = '15s'", client.QUERY, "ROLLBACK"]


def test_dns_mismatch_blocks_before_sql_connection(monkeypatch):
    monkeypatch.setattr(client.socket, "getaddrinfo", lambda *args, **kwargs: [
        (None, None, None, None, ("4.230.137.101", 5432))])
    driver = MagicMock()
    with pytest.raises(RuntimeError, match="DNS"):
        client.run(driver, "test-secret", control.link.HOST, "10.74.1.4")
    driver.connect.assert_not_called()


def test_dependency_restoration_does_not_inherit_secret(monkeypatch, capsys):
    monkeypatch.setenv("SQL_PROBE_PASSWORD", "test-secret")
    monkeypatch.setenv("SQL_PROBE_HOST", control.link.HOST)
    monkeypatch.setenv("SQL_PROBE_EXPECTED_IP", "10.74.1.4")
    monkeypatch.setenv("SQL_PROBE_REQUIREMENTS", "psycopg[binary]==3.2.12\n")
    monkeypatch.setattr(client.sys, "path", list(client.sys.path))
    calls = []

    def restore(args, **kwargs):
        assert "SQL_PROBE_PASSWORD" not in os.environ
        assert "test-secret" not in str(args)
        calls.append(args)

    monkeypatch.setattr(client.subprocess, "run", restore)
    monkeypatch.setattr(client, "run", lambda *args: report())
    client.main()
    assert calls[0] == ["tdnf", "install", "-y", "python3-pip"]
    assert calls[1][1:4] == ["-m", "pip", "install"]
    assert "test-secret" not in capsys.readouterr().out


@pytest.mark.parametrize("mutation", ["none", "connected", "state-changed", "wrong-owner"])
def test_repair_is_bound_to_original_preconnection_missing_dependency(monkeypatch, tmp_path, mutation):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    credential = tmp_path / "secret.dpapi"
    credential.write_bytes(b"encrypted-test-data")
    monkeypatch.setattr(control, "credential_path", lambda: credential)
    monkeypatch.setattr(control, "authentication", lambda: None)
    monkeypatch.setattr(control.link, "context", lambda stage: {})
    control.save("auth", "owner", {
        "scope": control.link.PREFIX, "state": "Succeeded",
        "context": {"credentialFingerprint": hashlib.sha256(credential.read_bytes()).hexdigest()}})
    control.save("sql", "owner", {
        "scope": "other" if mutation == "wrong-owner" else control.link.PREFIX,
        "state": "Succeeded", "correlationId": "original"})
    state = {"state": "Terminated", "exitCode": 1, "finishTime": "original"}
    client_value = {"id": control.CLIENT, "properties": {"containers": [{
        "properties": {"instanceView": {"currentState": state}}}]}}
    logs = "No module named pip" if mutation != "connected" else client.MARKER
    control.save("sql", "actual", {"client": client_value, "logs": logs})
    current = copy.deepcopy(client_value)
    if mutation == "state-changed":
        current["properties"]["containers"][0]["properties"]["instanceView"]["currentState"][
            "finishTime"] = "different"
    monkeypatch.setattr(control.link, "get", lambda *args: current)
    if mutation == "none":
        assert control.context("sql-repair")["repairOriginalCorrelation"] == "original"
    else:
        with pytest.raises(RuntimeError, match="Repair"):
            control.context("sql-repair")


def test_approval_is_checked_before_operator_and_credentials(monkeypatch):
    operator, credential = MagicMock(), MagicMock()
    monkeypatch.setattr(control.japan, "operator", operator)
    monkeypatch.setattr(control, "password", credential)
    monkeypatch.setattr("sys.argv", ["private-sql", "provision", "auth"])
    with pytest.raises(ValueError, match="approval"):
        control.main()
    operator.assert_not_called()
    credential.assert_not_called()


def test_validation_never_saves_secure_payload_or_full_preview(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    monkeypatch.setattr(control, "require_unattempted", lambda stage: None)
    monkeypatch.setattr(control, "fingerprints", lambda: {"source": "hash"})
    monkeypatch.setattr(control, "password", lambda **kwargs: "test-secret")
    monkeypatch.setattr(control, "context", lambda stage: {"writerAddress": "10.74.1.4"})
    monkeypatch.setattr(control.japan, "cli", lambda args: None)
    monkeypatch.setattr(control, "body", lambda *args: {"properties": {
        "template": {"parameters": {"password": {"type": "secureString"}}},
        "parameters": {"password": {"value": "test-secret"}}}})
    arm = MagicMock()
    arm.deployment.side_effect = [{}, {"status": "Succeeded", "properties": {"changes": [
        {**changes("auth")[0], "after": {"administratorLoginPassword": "test-secret"}}]}}]
    control.validate("auth", arm)
    saved = control.path("auth", "validation").read_text()
    assert "test-secret" not in saved and '"after"' not in saved
    assert "test-secret" not in capsys.readouterr().out
    assert all(call.args[1] in ("validate", "whatIf") for call in arm.deployment.call_args_list)


def test_original_owner_is_saved_before_create_and_prevents_replay(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    monkeypatch.setattr(control.japan, "cli", lambda args: [])
    monkeypatch.setattr(control, "fingerprints", lambda: {"source": "hash"})
    monkeypatch.setattr(control, "context", lambda stage: {"writerAddress": "10.74.1.4"})
    payload = {"properties": {"template": {"resources": []}, "parameters": {
        "password": {"value": "test-secret"}}}}
    monkeypatch.setattr(control, "body", lambda *args: copy.deepcopy(payload))
    control.save("auth", "validation", {
        "scope": control.link.PREFIX, "at": time.time(), "fingerprints": {"source": "hash"},
        "context": {"writerAddress": "10.74.1.4"}, "changes": changes("auth"),
        "templateFingerprint": control.template_fingerprint(payload),
    })
    arm = MagicMock()

    def submit(*args):
        assert control.path("auth", "owner").exists()
        assert "test-secret" not in control.path("auth", "owner").read_text()
        raise RuntimeError("Simulated uncertain submission")

    arm.deployment.side_effect = submit
    with pytest.raises(RuntimeError, match="uncertain"):
        control.provision("auth", arm)
    with pytest.raises(RuntimeError, match="ownership"):
        control.provision("auth", arm)
    assert arm.deployment.call_count == 1


def test_compiled_payload_is_bound_to_validation(monkeypatch, tmp_path):
    monkeypatch.setattr(control, "ROOT", tmp_path)
    (tmp_path / ".azure").mkdir()
    monkeypatch.setattr(control.japan, "cli", lambda args: [])
    monkeypatch.setattr(control, "fingerprints", lambda: {})
    monkeypatch.setattr(control, "context", lambda stage: {})
    monkeypatch.setattr(control, "body", lambda *args: {"properties": {"template": {"changed": True}}})
    control.save("auth", "validation", {
        "scope": control.link.PREFIX, "at": time.time(), "fingerprints": {}, "context": {},
        "changes": changes("auth"), "templateFingerprint": "not-current",
    })
    arm = MagicMock()
    with pytest.raises(RuntimeError, match="Compiled"):
        control.provision("auth", arm)
    arm.deployment.assert_not_called()


def test_secure_transport_rejects_foreign_host_and_redirects():
    arm = control.Arm()
    with pytest.raises(RuntimeError, match="crosses"):
        arm.request("POST", "https://example.com/anything", {"secret": "test-secret"})
    with pytest.raises(RuntimeError, match="redirect"):
        control.NoRedirect().redirect_request(None, None, 307, "redirect", {}, "https://example.com")


def test_arm_error_does_not_echo_secure_properties_or_token():
    arm = control.Arm()
    arm.credential = MagicMock()
    arm.credential.get_token.return_value.token = "unit-token"
    arm.opener = MagicMock()
    arm.opener.open.side_effect = urllib.error.HTTPError(
        "https://management.azure.com/", 400, "test-secret", {},
        io.BytesIO(json.dumps({"error": {
            "code": "InvalidTemplate", "message": "echoed test-secret unit-token"}}).encode()))
    with pytest.raises(RuntimeError, match="InvalidTemplate") as raised:
        arm.request("POST", "https://management.azure.com/subscriptions/"
                    + control.link.SUBSCRIPTION + "/test", {"secureValue": "test-secret"})
    assert "test-secret" not in str(raised.value) and "unit-token" not in str(raised.value)
