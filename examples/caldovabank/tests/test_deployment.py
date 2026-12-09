import datetime
import types

import pytest
from azure.core.exceptions import ResourceNotFoundError
from cryptography import x509
from cryptography.hazmat.primitives import serialization

from app.discovery import hardware
from tools.credentials import certificates, provision


def test_tls_bundle_matches_private_database_hostname_and_key():
    bundle = certificates()
    ca = x509.load_pem_x509_certificate(bundle["db-tls-ca"].encode())
    cert = x509.load_pem_x509_certificate(bundle["db-tls-cert"].encode())
    key = serialization.load_pem_private_key(bundle["db-tls-key"].encode(), password=None)
    cert.verify_directly_issued_by(ca)
    assert cert.public_key().public_numbers() == key.public_key().public_numbers()
    assert cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value.get_values_for_type(
        x509.DNSName) == ["database.caldova.internal"]
    assert cert.not_valid_after_utc > datetime.datetime.now(datetime.timezone.utc)


class Vault:
    def __init__(self, values):
        self.values = dict(values)

    def get_secret(self, name):
        if name not in self.values:
            raise ResourceNotFoundError()
        return types.SimpleNamespace(value=self.values[name])

    def set_secret(self, name, value, tags):
        self.values[name] = value


def test_credential_bootstrap_is_non_rotating_and_rejects_partial_tls():
    vault = Vault({})
    assert len(provision(vault)["created"]) == 5
    before = dict(vault.values)
    assert provision(vault)["created"] == []
    assert vault.values == before
    with pytest.raises(RuntimeError, match="Incomplete TLS"):
        provision(Vault({"db-tls-key": "existing"}))


@pytest.mark.parametrize("replica_count,public,valid", [
    (1, "Enabled", True), (2, "Enabled", False), (0, "Enabled", False),
    (1, "Disabled", False),
])
@pytest.mark.parametrize("region", ["centralus", "westus3"])
@pytest.mark.parametrize("firewall_ranges", [
    [("0.0.0.0", "0.0.0.0")],
    [],
    [("0.0.0.0", "255.255.255.255")],
    [("0.0.0.0", "0.0.0.0"), ("1.2.3.4", "1.2.3.4")],
])
def test_topology_uses_actual_replica_resources_not_missing_pool_defaults(
        store, monkeypatch, replica_count, public, valid, region, firewall_ranges):
    monkeypatch.setenv("HORIZON_ID", "/bank")
    store.write("bootstrap/capabilities.json", {"value": [{
        "location": "centralus", "poolCapabilities": {"supportedProcessors": [{
            "name": "Intel", "supportedGenerations": [{
                "computeGeneration": 1, "supportedComputeModels": [{
                    "type": "Provisioned", "supportedComputeSizes": [{
                        "vCores": 8, "memoryPerVCoreInMb": 8192,
                    }],
                }],
            }],
        }]},
    }]})
    def observed(store, resource, version):
        if resource.endswith("/firewallRules"):
            assert version == "2026-01-20-preview"
            return {"value": [{"properties": {
                "startIpAddress": start, "endIpAddress": end,
            }} for start, end in firewall_ranges]}
        if resource.endswith("/replicas"):
            return {"value": [{"properties": {
                "role": "ReadWrite" if i == 0 else "Read", "status": "Succeeded",
            }} for i in range(replica_count)]}
        if resource.endswith("/DefaultPool"):
            return {"properties": {"computeModel": {
                "computeProcessor": "Intel", "type": "Provisioned", "vCores": 8,
            }}}
        assert version == "2026-01-20-preview"
        return {"location": region, "properties": {
            "network": {"publicNetworkAccess": public},
        }}
    monkeypatch.setattr("app.discovery.arm_get", observed)
    if valid and region == "centralus" and firewall_ranges == [("0.0.0.0", "0.0.0.0")]:
        result = hardware(store, "horizon")
        assert result["cores"] == 8 and result["memory_gib"] == 64
        assert result["replicas"] == 0 and result["compute_ha"] is False
        assert result["network"] == {"publicAccess": "Enabled", "azureServicesAllowed": True}
    else:
        with pytest.raises(RuntimeError):
            hardware(store, "horizon")
