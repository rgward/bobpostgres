"""Single-tenant, operator-only App Service sign-in using secretless MI federation."""
import argparse
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request

from azure.identity import AzureCliCredential

from tools import japan

SUBSCRIPTION = "5c5037e5-d3f1-4e7b-b3a9-f6bf94902b30"
GROUP = "caldovabank-krc-orcas-pl-rg"
TENANT = "72f988bf-86f1-41af-91ab-2d7cd011db47"
OPERATOR = japan.OPERATOR
PREFIX = f"/subscriptions/{SUBSCRIPTION}/resourceGroups/{GROUP}"
DISPLAY_NAME = "caldova-bank-orcas-dashboard"
FEDERATION_NAME = "caldova-dashboard-managed-identity"
ASSERTION_SETTING = "OVERRIDE_USE_MI_FIC_ASSERTION_CLIENTID"
MARKER = PREFIX + "/dashboard"
VERSION = "2024-11-01"
STATE = japan.ROOT / ".azure" / "orcas-dashboard-identity.local.json"


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, request, response, code, message, headers, url):
        raise RuntimeError("Identity configuration HTTP redirect refused")


class Client:
    def __init__(self):
        self.credential = AzureCliCredential(tenant_id=TENANT)
        self.opener = urllib.request.build_opener(NoRedirect())

    def close(self):
        self.credential.close()

    def request(self, method, url, body=None):
        parsed = urllib.parse.urlsplit(url)
        if parsed.scheme != "https" or parsed.netloc not in (
            "graph.microsoft.com", "management.azure.com",
        ):
            raise RuntimeError("Identity configuration crosses approved HTTPS hosts")
        graph = parsed.netloc == "graph.microsoft.com"
        if (graph and not parsed.path.startswith("/v1.0/")
                or not graph and not parsed.path.lower().startswith(PREFIX.lower() + "/")):
            raise RuntimeError("Identity configuration crosses approved scope")
        token = self.credential.get_token(
            "https://graph.microsoft.com/.default" if graph
            else "https://management.azure.com/.default"
        ).token
        request = urllib.request.Request(
            url, method=method, data=json.dumps(body).encode() if body is not None else None,
            headers={"Authorization": "Bearer " + token, "Content-Type": "application/json"},
        )
        try:
            with self.opener.open(request, timeout=120) as response:
                data = response.read()
                return json.loads(data) if data else None
        except urllib.error.HTTPError as error:
            # Provider messages can contain echoed request properties.
            raise RuntimeError(
                f"Identity configuration {method} {parsed.netloc} failed: HTTP {error.code}"
            ) from None

    def graph(self, method, path, body=None):
        return self.request(method, "https://graph.microsoft.com/v1.0/" + path, body)

    def arm(self, method, path, body=None, version=VERSION):
        return self.request(
            method, "https://management.azure.com" + path + "?api-version=" + version, body,
        )


def check_operator():
    account = japan.cli(["account", "show", "--subscription", SUBSCRIPTION, "-o", "json"])
    operator = japan.cli(["ad", "signed-in-user", "show", "--query", "id", "-o", "json"])
    if account["id"] != SUBSCRIPTION or account["tenantId"] != TENANT or operator != OPERATOR:
        raise RuntimeError("Use the approved Orcas subscription, tenant and signed-in operator")


def origin_for(hostname):
    if (not isinstance(hostname, str)
            or not re.fullmatch(r"[a-z0-9][a-z0-9.-]*\.azurewebsites\.net", hostname)
            or ".." in hostname):
        raise RuntimeError("App Service default hostname is invalid")
    return "https://" + hostname


def auth_settings(client_id):
    return {
        "platform": {"enabled": True, "runtimeVersion": "~1"},
        "globalValidation": {
            "requireAuthentication": True,
            "unauthenticatedClientAction": "RedirectToLoginPage",
            "redirectToProvider": "azureactivedirectory",
            "excludedPaths": [],
        },
        "httpSettings": {"requireHttps": True},
        "identityProviders": {"azureActiveDirectory": {
            "enabled": True,
            "registration": {
                "clientId": client_id,
                "openIdIssuer": f"https://login.microsoftonline.com/{TENANT}/v2.0",
                "clientSecretSettingName": ASSERTION_SETTING,
            },
            "login": {"loginParameters": ["scope=openid profile email"]},
            "validation": {
                "allowedAudiences": [client_id],
                "defaultAuthorizationPolicy": {"allowedPrincipals": {"identities": [OPERATOR]}},
            },
        }},
        "login": {"tokenStore": {"enabled": False}, "preserveUrlFragmentsForLogins": False},
    }


def ensure_registration(client, origin):
    callback = origin + "/.auth/login/aad/callback"
    query = urllib.parse.urlencode({
        "$filter": f"displayName eq '{DISPLAY_NAME}'",
        "$select": "id,appId,displayName,tags,signInAudience,web,api",
    })
    result = client.graph("GET", "applications?" + query)
    if "@odata.nextLink" in result or len(result["value"]) > 1:
        raise RuntimeError("Dashboard registration ownership is ambiguous")
    desired = {
        "displayName": DISPLAY_NAME, "signInAudience": "AzureADMyOrg", "tags": [MARKER],
        "web": {
            "redirectUris": [callback],
            "implicitGrantSettings": {"enableIdTokenIssuance": True, "enableAccessTokenIssuance": False},
        },
        "api": {"requestedAccessTokenVersion": 2},
        "requiredResourceAccess": [],
    }
    if result["value"]:
        registration = result["value"][0]
        if MARKER not in registration.get("tags", []) or registration["signInAudience"] != "AzureADMyOrg":
            raise RuntimeError("Existing dashboard app registration is not owned by this deployment")
        if registration["web"].get("redirectUris") != [callback]:
            raise RuntimeError("Dashboard callback differs; inspect instead of changing an existing registration")
    else:
        registration = client.graph("POST", "applications", desired)
    registration_id, client_id = registration["id"], registration["appId"]
    query = urllib.parse.urlencode({
        "$filter": f"appId eq '{client_id}'", "$select": "id,appId",
    })
    principals = client.graph("GET", "servicePrincipals?" + query)
    if "@odata.nextLink" in principals or len(principals["value"]) > 1:
        raise RuntimeError("Dashboard service principal ownership is ambiguous")
    if not principals["value"]:
        client.graph("POST", "servicePrincipals", {"appId": client_id, "tags": [MARKER]})
    return {"id": registration_id, "appId": client_id}


def verify_auth(actual, client_id):
    expected = auth_settings(client_id)
    for key in ("platform", "globalValidation", "httpSettings"):
        for field, value in expected[key].items():
            if field == "excludedPaths" and actual.get(key, {}).get(field) in (None, []):
                continue
            if actual.get(key, {}).get(field) != value:
                raise RuntimeError("Required platform authentication did not persist")
    provider = actual.get("identityProviders", {}).get("azureActiveDirectory", {})
    desired = expected["identityProviders"]["azureActiveDirectory"]
    if provider.get("enabled") is not True:
        raise RuntimeError("Microsoft Entra provider is not enabled")
    for field, value in desired["registration"].items():
        if provider.get("registration", {}).get(field) != value:
            raise RuntimeError("Required Entra registration did not persist")
    validation = provider.get("validation", {})
    if (validation.get("allowedAudiences") != [client_id]
            or validation.get("defaultAuthorizationPolicy", {}).get(
                "allowedPrincipals", {}).get("identities") != [OPERATOR]):
        raise RuntimeError("Operator-only Entra authentication did not persist")
    authorization = validation.get("defaultAuthorizationPolicy", {})
    if authorization.get("allowedPrincipals", {}).get("groups"):
        raise RuntimeError("Dashboard authentication unexpectedly permits group access")


def configure(app_name, identity_id):
    """Configure while the new site is deny-all; never opens its public access."""
    check_operator()
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{2,58}", app_name):
        raise RuntimeError("Invalid dashboard site name")
    site_id = PREFIX + "/providers/Microsoft.Web/sites/" + app_name
    identity_prefix = PREFIX + "/providers/Microsoft.ManagedIdentity/userAssignedIdentities/"
    if (not identity_id.startswith(identity_prefix)
            or not re.fullmatch(r"[a-zA-Z0-9_-]+", identity_id.removeprefix(identity_prefix))):
        raise RuntimeError("Dashboard identity is outside approved resource group")
    client = Client()
    try:
        site = client.arm("GET", site_id)
        if (site.get("id", "").lower() != site_id.lower()
                or site["location"].replace(" ", "").lower() != "koreacentral"):
            raise RuntimeError("Dashboard is outside the approved deployment scope")
        config = client.arm("GET", site_id + "/config/web")["properties"]
        if config.get("ipSecurityRestrictionsDefaultAction") != "Deny" or any(
            rule.get("action") == "Allow" for rule in config.get("ipSecurityRestrictions", [])
        ):
            raise RuntimeError("Configure authentication before exposing the new dashboard")
        attached = {key.lower() for key in site.get("identity", {}).get("userAssignedIdentities", {})}
        if identity_id.lower() not in attached:
            raise RuntimeError("Exclusive dashboard managed identity is not attached")
        resources = japan.cli([
            "resource", "list", "--subscription", SUBSCRIPTION,
            "--query", "[].{id:id,identity:identity}", "-o", "json",
        ])
        consumers = {
            resource["id"].lower() for resource in resources
            if identity_id.lower() in {
                key.lower() for key in (resource.get("identity") or {}).get(
                    "userAssignedIdentities", {})
            }
        }
        if consumers != {site_id.lower()}:
            raise RuntimeError("Dashboard authentication identity must be exclusive to this site")
        identity = client.arm("GET", identity_id, version="2023-01-31")
        if identity["properties"]["tenantId"] != TENANT:
            raise RuntimeError("Dashboard managed identity is outside the approved tenant")
        origin = origin_for(site["properties"]["defaultHostName"])
        registration = ensure_registration(client, origin)
        desired = {
            "name": FEDERATION_NAME, "issuer": f"https://login.microsoftonline.com/{TENANT}/v2.0",
            "subject": identity["properties"]["principalId"], "audiences": ["api://AzureADTokenExchange"],
        }
        federations = client.graph(
            "GET", "applications/" + registration["id"] + "/federatedIdentityCredentials",
        )
        if "@odata.nextLink" in federations:
            raise RuntimeError("Dashboard federation inventory is incomplete")
        if federations["value"]:
            if len(federations["value"]) != 1 or any(
                federations["value"][0].get(key) != value for key, value in desired.items()
            ):
                raise RuntimeError("Existing dashboard federation differs; no implicit changes allowed")
        else:
            client.graph(
                "POST", "applications/" + registration["id"] + "/federatedIdentityCredentials", desired,
            )
        settings = client.arm("POST", site_id + "/config/appsettings/list")["properties"]
        settings.update({
            "APP_ACCESS_MODE": "entra", "APP_ALLOWED_OBJECT_ID": OPERATOR, "APP_TENANT_ID": TENANT,
            "APP_ORIGIN": origin,
            ASSERTION_SETTING: identity["properties"]["clientId"],
        })
        client.arm("PUT", site_id + "/config/appsettings", {"properties": settings})
        sticky = client.arm("GET", site_id + "/config/slotConfigNames")["properties"]
        sticky["appSettingNames"] = sorted(set(sticky.get("appSettingNames", [])) | {ASSERTION_SETTING})
        client.arm("PUT", site_id + "/config/slotConfigNames", {"properties": sticky})
        client.arm("PUT", site_id + "/config/authsettingsV2", {
            "properties": auth_settings(registration["appId"]),
        })
        verify_auth(
            client.arm("GET", site_id + "/config/authsettingsV2")["properties"], registration["appId"],
        )
        persisted = client.arm("POST", site_id + "/config/appsettings/list")["properties"]
        for key in ("APP_ACCESS_MODE", "APP_ALLOWED_OBJECT_ID", "APP_TENANT_ID",
                    "APP_ORIGIN", ASSERTION_SETTING):
            if persisted.get(key) != settings[key]:
                raise RuntimeError("Dashboard authentication app settings did not persist")
        proof = {
            "siteId": site_id, "identityId": identity_id, "origin": origin,
            "appId": registration["appId"], "registrationId": registration["id"],
            "operatorRestricted": True, "secretless": True, "observedAt": time.time(),
        }
        STATE.write_text(json.dumps(proof, indent=2))
        return proof
    finally:
        client.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--app-name", required=True)
    parser.add_argument("--identity-id", required=True)
    parser.add_argument("--approve", action="store_true")
    arguments = parser.parse_args()
    if not arguments.approve:
        parser.error("Explicit approved dashboard authentication provisioning requires --approve")
    result = configure(arguments.app_name, arguments.identity_id)
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
