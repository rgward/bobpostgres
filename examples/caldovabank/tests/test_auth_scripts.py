import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(not shutil.which("pwsh"), reason="PowerShell required")


def powershell(script):
    result = subprocess.run(
        ["pwsh", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command",
         ". ./scripts/Common.ps1; " + script],
        cwd=ROOT, capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "VERIFIED" in result.stdout


@pytest.mark.parametrize("cidr", [
    "203.0.113.7/24", "0.0.0.0/0", "127.0.0.1/32", "10.1.2.3/32",
    "192.168.1.2/32", "::1/128", "300.1.2.3/32", "1.2.3.4/8",
    "172.16.0.1/32", "224.0.0.1/32", "1.2.3/32",
    "4.255.188.38/24", "4.255.188.0/23", "0.0.0.0/24",
])
def test_operator_address_rejects_broad_or_invalid_ranges(cidr):
    powershell(f"""
    $blocked=$false
    try {{ Assert-OperatorIp '{cidr}' }} catch {{ $blocked=$true }}
    if (-not $blocked) {{ throw 'Unsafe address accepted' }}
    Write-Output VERIFIED
    """)


@pytest.mark.parametrize("cidr", ["66.169.187.67/32", "4.255.188.0/24"])
def test_explicit_operator_address_or_shared_egress_network(cidr):
    powershell(f"Assert-OperatorIp '{cidr}'; Write-Output VERIFIED")


@pytest.mark.parametrize("mode", ["restricted", "shared-egress", "approved-extra", "public", "extra-ip", "scm-open", "wrong-ip", "header-rule"])
def test_dashboard_and_scm_must_use_exact_operator_allowlist(mode):
    powershell(r"""
    $script:mode='""" + mode + r"""'
    $o=@{operatorIpCidr=@{value='66.169.187.67/32'};appName=@{value='app'}}
    if ($script:mode -in @('shared-egress','approved-extra')) { $o.operatorIpCidr.value='4.255.188.0/24' }
    function Invoke-Az {
      param([string[]]$Arguments,[switch]$Json)
      $allow=@{ipAddress='66.169.187.67/32';action='Allow';headers=$null}
      if ($script:mode -in @('shared-egress','approved-extra')) { $allow.ipAddress='4.255.188.0/24' }
      $config=@{
        ipSecurityRestrictionsDefaultAction='Deny'
        scmIpSecurityRestrictionsDefaultAction='Deny'
        scmIpSecurityRestrictionsUseMain=$true
        ipSecurityRestrictions=@($allow)
      }
      switch ($script:mode) {
        approved-extra { $config.ipSecurityRestrictions+=@{ipAddress='66.169.187.67/32';action='Allow'} }
        public { $config.ipSecurityRestrictionsDefaultAction='Allow' }
        extra-ip { $config.ipSecurityRestrictions+=@{ipAddress='1.2.3.4/32';action='Allow'} }
        scm-open { $config.scmIpSecurityRestrictionsUseMain=$false }
        wrong-ip { $allow.ipAddress='1.2.3.4/32' }
        header-rule { $allow.headers=@{'x-forwarded-for'=@('anything')} }
      }
      return ($config | ConvertTo-Json -Depth 10 | ConvertFrom-Json -Depth 10)
    }
    $blocked=$false
    try { Assert-IpRestriction subscription group $o } catch { $blocked=$true }
    if ($blocked -ne ($script:mode -notin @('restricted','shared-egress','approved-extra'))) { throw 'Incorrect restriction decision' }
    Write-Output VERIFIED
    """)


@pytest.mark.parametrize("mode", ["known", "other-error", "other-role", "multiple", "succeeded"])
def test_resume_only_accepts_the_inspected_removed_role_failure(mode):
    powershell(r"""
    $script:mode='""" + mode + r"""'
    function Invoke-Az {
      param([string[]]$Arguments,[switch]$Json)
      if ($Arguments[1] -eq 'group') {
        return @{properties=@{provisioningState=$(if ($script:mode -eq 'succeeded') {'Succeeded'} else {'Failed'})}}
      }
      $operation=@{properties=@{
        provisioningState='Failed'
        targetResource=@{resourceType='Microsoft.Authorization/roleDefinitions';resourceName='e5a8b6ce-004a-50e9-9aeb-36d604b51eed'}
        statusMessage=@{error=@{code='RoleDefinitionLimitExceeded'}}
      }}
      if ($script:mode -eq 'other-error') { $operation.properties.statusMessage.error.code='AnotherFailure' }
      if ($script:mode -eq 'other-role') { $operation.properties.targetResource.resourceName='unrelated' }
      if ($script:mode -eq 'multiple') { return @($operation,$operation) }
      return @($operation)
    }
    $blocked=$false
    try { $null=Assert-FoundationResume subscription group } catch { $blocked=$true }
    if ($blocked -ne ($script:mode -ne 'known')) { throw 'Incorrect resume decision' }
    Write-Output VERIFIED
    """)


def test_only_builtin_data_roles_and_no_ticket_login_infrastructure():
    source = (ROOT / "infra/main.bicep").read_text()
    assert "scope: storage" not in source
    assert "scope: containers[0]" in source and "scope: containers[1]" in source
    for removed in ("ticketConsumerRole", "appSessionRole", "appTicketRole", "'login-tickets'", "'sessions'"):
        assert removed not in source
    assert "ipSecurityRestrictionsDefaultAction: 'Deny'" in source
    assert "scmIpSecurityRestrictionsUseMain: true" in source
    assert "APP_ACCESS_MODE: 'ip-restricted'" in source
    common = (ROOT / "scripts/Common.ps1").read_text()
    assert "Get-LoginTicket" not in common and "get-access-token" not in common
    assert "Microsoft.Authorization/roleDefinitions/write" not in common
    preflight = (ROOT / "scripts/00-preflight.ps1").read_text()
    assert "Get-Control" not in preflight
    assert "tools\\readiness.py" in preflight


def test_repair_only_writes_web_configuration_and_preserves_policy_managed_resources():
    import re
    source = (ROOT / "infra/repair.bicep").read_text()
    writable = re.findall(r"resource \w+ '([^']+)' = \{", source)
    assert writable == [
        "Microsoft.Web/sites/config@2023-12-01",
        "Microsoft.Web/sites/config@2023-12-01",
    ]
    assert "Microsoft.Compute/virtualMachines" not in source
    assert "Microsoft.Authorization/roleAssignments" not in source
    assert "Microsoft.Authorization/roleDefinitions" not in source
    assert "ipSecurityRestrictionsDefaultAction: 'Deny'" in source
    assert "scmIpSecurityRestrictionsUseMain: true" in source
    deploy = (ROOT / "scripts/02-deploy.ps1").read_text()
    assert "'dist/repair.json'" in deploy
    assert "Assert-FoundationResume" in deploy
    assert "Cannot update agents during a run" in deploy


@pytest.mark.parametrize(("name", "kind", "blocked"), [
    ("caldova.internal", "Microsoft.Network/privateDnsZones", False),
    ("caldova.internal/caldova-vnet", "Microsoft.Network/privateDnsZones/virtualNetworkLinks", False),
    ("privatelink.horizondb.azure.com", "Microsoft.Network/privateDnsZones", False),
    ("privatelink.horizondb.azure.com/caldova-horizon", "Microsoft.Network/privateDnsZones/virtualNetworkLinks", False),
    ("unrelated.internal", "Microsoft.Network/privateDnsZones", True),
    ("caldova.internal/another-vnet", "Microsoft.Network/privateDnsZones/virtualNetworkLinks", True),
    ("caldova.internal", "Microsoft.Compute/virtualMachines", True),
])
def test_group_reuse_accepts_only_exact_owned_dns_resources(name, kind, blocked):
    powershell(f"""
    $blocked=$false
    try {{ Assert-OwnedResources -Resources @(@{{name='{name}';type='{kind}'}}) }} catch {{ $blocked=$true }}
    if ($blocked -ne ${str(blocked).lower()}) {{ throw 'Incorrect ownership decision' }}
    Write-Output VERIFIED
    """)


@pytest.mark.parametrize("mode", ["rw", "readonly-only", "other-pool", "unapproved", "other-cluster", "other-subnet", "missing-primary"])
def test_private_primary_uses_authoritative_nic_metadata_not_optional_custom_dns(mode):
    powershell(r"""
    $script:mode='""" + mode + r"""'
    $endpoint=@{
      subnet=@{id='/subnet'}
      customDnsConfigs=@()
      privateLinkServiceConnections=@(@{
        privateLinkServiceId='/horizon';groupIds=@('DefaultPool')
        privateLinkServiceConnectionState=@{status='Approved'}
      })
      networkInterfaces=@(@{id='/nic'})
    }
    switch ($script:mode) {
      unapproved { $endpoint.privateLinkServiceConnections[0].privateLinkServiceConnectionState.status='Pending' }
      other-cluster { $endpoint.privateLinkServiceConnections[0].privateLinkServiceId='/other' }
      other-subnet { $endpoint.subnet.id='/other' }
    }
    function Invoke-Az {
      param([string[]]$Arguments,[switch]$Json)
      if ($Arguments[0] -eq 'rest') {
        return @{properties=@{fullyQualifiedDomainName=$(if ($script:mode -eq 'missing-primary') {''} else {'cluster.observed.centralus.horizondb.azure.com'})}}
      }
      return @{ipConfigurations=@(@{privateLinkConnectionProperties=@{
        groupId=$(if ($script:mode -eq 'other-pool') {'AnotherPool'} else {'DefaultPool'})
        requiredMemberName=$(if ($script:mode -eq 'readonly-only') {'ro'} else {'rw'})
        fqdns=@('observed.centralus.horizondb.azure.com')
      }})}
    }
    $blocked=$false
    try {
      $hosts=@(Get-HorizonPrimaryHosts subscription $endpoint /horizon /subnet DefaultPool)
      if ($hosts.Count -ne 1 -or $hosts[0] -ne 'cluster.observed.centralus.horizondb.azure.com') { throw 'Wrong primary' }
    } catch { $blocked=$true }
    if ($blocked -ne ($script:mode -ne 'rw')) { throw 'Incorrect primary discovery decision' }
    Write-Output VERIFIED
    """)
