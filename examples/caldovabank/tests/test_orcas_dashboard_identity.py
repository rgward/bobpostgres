import copy

import pytest

from tools import orcas_dashboard_identity as identity


def test_secretless_single_tenant_operator_only_authentication():
    settings = identity.auth_settings("test-client")
    assert settings["platform"]["enabled"] is True
    assert settings["httpSettings"]["requireHttps"] is True
    assert settings["globalValidation"] == {
        "requireAuthentication": True, "unauthenticatedClientAction": "RedirectToLoginPage",
        "redirectToProvider": "azureactivedirectory", "excludedPaths": [],
    }
    provider = settings["identityProviders"]["azureActiveDirectory"]
    assert provider["registration"]["clientSecretSettingName"] == identity.ASSERTION_SETTING
    assert identity.TENANT in provider["registration"]["openIdIssuer"]
    assert provider["validation"]["defaultAuthorizationPolicy"] == {
        "allowedPrincipals": {"identities": [identity.OPERATOR]},
    }
    identity.verify_auth(settings, "test-client")


def test_azure_reserved_authentication_flag_is_not_written_as_app_setting():
    source = (identity.japan.ROOT / "tools/orcas_dashboard_identity.py").read_text()
    assert '"WEBSITE_AUTH_ENABLED":' not in source
    for template in ("korea-orcas-dashboard.bicep", "korea-orcas-dashboard-app.bicep"):
        assert "name: 'WEBSITE_AUTH_ENABLED'" not in (
            identity.japan.ROOT / "infra" / template).read_text()


@pytest.mark.parametrize("section,key,value", [
    ("platform", "enabled", False),
    ("globalValidation", "requireAuthentication", False),
    ("globalValidation", "unauthenticatedClientAction", "AllowAnonymous"),
    ("globalValidation", "excludedPaths", ["/api/status"]),
    ("httpSettings", "requireHttps", False),
])
def test_auth_verification_rejects_weakened_platform(section, key, value):
    settings = identity.auth_settings("client")
    settings[section][key] = value
    with pytest.raises(RuntimeError):
        identity.verify_auth(settings, "client")


def test_auth_verification_rejects_wider_operator_access():
    settings = identity.auth_settings("client")
    provider = settings["identityProviders"]["azureActiveDirectory"]
    provider["validation"]["defaultAuthorizationPolicy"]["allowedPrincipals"]["identities"].append("other")
    with pytest.raises(RuntimeError):
        identity.verify_auth(settings, "client")


def test_auth_verification_accepts_azure_additional_empty_fields():
    settings = identity.auth_settings("client")
    settings["globalValidation"]["excludedPaths"] = None
    validation = settings["identityProviders"]["azureActiveDirectory"]["validation"]
    validation["defaultAuthorizationPolicy"]["allowedPrincipals"]["groups"] = None
    validation["defaultAuthorizationPolicy"]["allowedApplications"] = None
    identity.verify_auth(settings, "client")


@pytest.mark.parametrize("host", [
    "evil.example", "site.azurewebsites.net.evil.example", "https://site.azurewebsites.net",
    "site.azurewebsites.net/path", "site..azurewebsites.net", None,
])
def test_identity_rejects_untrusted_callback_hosts(host):
    with pytest.raises(RuntimeError):
        identity.origin_for(host)


def test_identity_uses_observed_default_hostname():
    assert identity.origin_for("demo-abc.koreacentral-01.azurewebsites.net") == (
        "https://demo-abc.koreacentral-01.azurewebsites.net"
    )


class Graph:
    def __init__(self, registrations, principals=None):
        self.registrations = registrations
        self.principals = principals or []
        self.calls = []

    def graph(self, method, path, body=None):
        self.calls.append((method, path, copy.deepcopy(body)))
        if method == "GET" and path.startswith("applications?"):
            return {"value": self.registrations}
        if method == "GET" and path.startswith("servicePrincipals?"):
            return {"value": self.principals}
        if method == "POST" and path == "applications":
            return {**body, "id": "object", "appId": "client"}
        if method == "POST" and path == "servicePrincipals":
            return {"id": "service-principal", **body}
        raise AssertionError((method, path))


def test_identity_creates_minimal_single_tenant_registration_without_secrets_or_api_permissions():
    graph = Graph([])
    assert identity.ensure_registration(graph, "https://site.azurewebsites.net") == {
        "id": "object", "appId": "client",
    }
    application = next(body for method, path, body in graph.calls if method == "POST" and path == "applications")
    assert application["requiredResourceAccess"] == []
    assert application["signInAudience"] == "AzureADMyOrg"
    assert application["web"]["redirectUris"] == ["https://site.azurewebsites.net/.auth/login/aad/callback"]
    assert application["tags"] == [identity.MARKER]
    assert "passwordCredentials" not in application


@pytest.mark.parametrize("registrations", [
    [{"id": "other", "appId": "other", "tags": [], "signInAudience": "AzureADMyOrg"}],
    [{"id": "other", "appId": "other", "tags": [identity.MARKER], "signInAudience": "AzureADMultipleOrgs"}],
    [{"id": "a"}, {"id": "b"}],
])
def test_identity_refuses_ambiguous_or_unowned_registrations(registrations):
    graph = Graph(registrations)
    with pytest.raises(RuntimeError):
        identity.ensure_registration(graph, "https://site.azurewebsites.net")
    assert all(method == "GET" for method, _, _ in graph.calls)


def test_identity_reuses_exact_owned_registration_and_service_principal():
    graph = Graph([{
        "id": "object", "appId": "client", "signInAudience": "AzureADMyOrg",
        "tags": [identity.MARKER],
        "web": {"redirectUris": ["https://site.azurewebsites.net/.auth/login/aad/callback"]},
    }], [{"id": "service-principal", "appId": "client"}])
    assert identity.ensure_registration(graph, "https://site.azurewebsites.net")["appId"] == "client"
    assert all(method == "GET" for method, _, _ in graph.calls)


@pytest.mark.parametrize("restrictions", [
    {"ipSecurityRestrictionsDefaultAction": "Allow", "ipSecurityRestrictions": []},
    {"ipSecurityRestrictionsDefaultAction": "Deny", "ipSecurityRestrictions": [{"action": "Allow"}]},
])
def test_identity_does_not_provision_sign_in_on_an_already_exposed_site(monkeypatch, restrictions):
    class PublicSite:
        calls = []

        def arm(self, method, path, body=None):
            self.calls.append(method)
            if path.endswith("/config/web"):
                return {"properties": restrictions}
            return {
                "id": path, "location": "koreacentral",
                "properties": {"defaultHostName": "site.azurewebsites.net"},
            }

        def close(self):
            pass

    client = PublicSite()
    monkeypatch.setattr(identity, "check_operator", lambda: None)
    monkeypatch.setattr(identity, "Client", lambda: client)
    with pytest.raises(RuntimeError, match="before exposing"):
        identity.configure(
            "caldova-orcas-dashboard",
            identity.PREFIX + "/providers/Microsoft.ManagedIdentity/userAssignedIdentities/dashboard",
        )
    assert client.calls == ["GET", "GET"]


def test_identity_rejects_cross_group_identity_before_any_api_calls(monkeypatch):
    monkeypatch.setattr(identity, "check_operator", lambda: None)
    with pytest.raises(RuntimeError, match="outside approved resource group"):
        identity.configure(
            "caldova-orcas-dashboard",
            "/subscriptions/other/resourceGroups/other/providers/"
            "Microsoft.ManagedIdentity/userAssignedIdentities/dashboard",
        )
