"""Offline HA orchestration tests: no Azure commands or network requests."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(not shutil.which("pwsh"), reason="PowerShell is required")

MOCKS = r"""
function Assert-Operator {}
function Get-Control { return @{} }
function Invoke-Control {
    return @{ phase='completed'; maintenance=@{done=$true} }
}
function Get-Outputs { return @{storageName=@{value='bankfixture'}} }
function Invoke-Az {
    param([string[]]$Arguments, [switch]$Json)
    $line = $Arguments -join ' '
    Add-Content "$script:Root\trace.txt" $line
    if ($Arguments[0] -eq 'rest') {
        if ($line -match '/replicas\?') {
            $zone = if ($env:HA_TEST_MODE -eq 'wrong-zone') {'2'} else {'1'}
            return @{value=@(@{name='primary';properties=@{role='ReadWrite';status='Succeeded';availabilityZone=$zone}})}
        }
        if ($line -match '/pools/DefaultPool\?') {
            if ($line -notmatch '2026-10-01-preview') {throw 'Wrong compute schema'}
            return @{properties=@{computeModel=@{type='Provisioned';computeProcessor='Intel';vCores=8}}}
        }
        if ($line -match '/virtualMachines/') {
            return @{location='centralus';zones=@('1');properties=@{
                hardwareProfile=@{vmSize='Standard_E8ds_v5'}
                osProfile=@{linuxConfiguration=@{ssh=@{publicKeys=@(@{keyData='ssh-ed25519 fixture'})}}}
            }}
        }
        return @{location='centralus';properties=@{provisioningState='Succeeded'}}
    }
    if ($line -match '^bicep build') {
        $out = $Arguments[[Array]::IndexOf($Arguments, '--outfile')+1]
        Set-Content $out '{"resources":[]}'
        return
    }
    if ($line -match '^deployment group validate') {
        return @{properties=@{provisioningState='Succeeded'}}
    }
    if ($line -match '^deployment group what-if') {
        $type = if ($env:HA_TEST_MODE -eq 'modify') {'Modify'} else {'Create'}
        return @{changes=@(@{changeType=$type;resourceId='/bank/standby'})}
    }
    if ($line -match '^storage blob lease acquire') {
        if ($Arguments -notcontains '--proposed-lease-id') {throw 'Caller must persist its proposed lease ID'}
        return 'fixture-lease'
    }
    if ($line -match '^storage blob download') {
        $out = $Arguments[[Array]::IndexOf($Arguments, '--file')+1]
        $state = if ($line -match 'active.json') {
            if ($env:HA_TEST_MODE -eq 'race') {'{"phase":"measuring"}'} else {'{"phase":"completed"}'}
        } else {'{"done":true}'}
        Set-Content $out $state
        return
    }
    if ($line -match '^storage blob lease release') { return }
    if ($line -match '^deployment group create') {
        if ($env:HA_TEST_MODE -eq 'uncertain') {throw 'Unknown Azure deployment outcome'}
        return @{properties=@{provisioningState='Succeeded'}}
    }
    throw "Unexpected CLI call: $line"
}
"""


def invoke(tmp_path, commands, mode="success"):
    scripts = tmp_path / "scripts"
    scripts.mkdir(exist_ok=True)
    shutil.copy(ROOT / "scripts/06-ha.ps1", scripts)
    (scripts / "Common.ps1").write_text((ROOT / "scripts/Common.ps1").read_text() + MOCKS)
    command = (
        "$ErrorActionPreference='Stop'; "
        f"$env:HA_TEST_MODE='{mode}'; Set-Location '{tmp_path}'; "
        + commands
    )
    return subprocess.run(
        ["pwsh", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", command],
        capture_output=True, text=True, timeout=25,
    )


def trace(tmp_path):
    path = tmp_path / "trace.txt"
    return path.read_text().splitlines() if path.exists() else []


def test_inspect_is_read_only_and_does_not_claim_ha(tmp_path):
    result = invoke(tmp_path, "& './scripts/06-ha.ps1'")
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert report["migrationComplete"] is False
    assert report["horizonReplicas"] == 1
    assert all(line.startswith("rest --method get") for line in trace(tmp_path))
    assert not (tmp_path / "dist").exists()


def test_provision_requires_approval_before_any_cloud_query(tmp_path):
    result = invoke(tmp_path, "& './scripts/06-ha.ps1' -Phase Provision")
    assert result.returncode != 0
    assert "requires explicit -Approve" in result.stderr
    assert trace(tmp_path) == []


@pytest.mark.parametrize("mode,message", [
    ("wrong-zone", "Unexpected HorizonDB topology"),
    ("modify", "HA preview includes Modify"),
])
def test_validation_rejects_unapproved_topology_or_resource_changes(tmp_path, mode, message):
    result = invoke(tmp_path, "& './scripts/06-ha.ps1' -Phase Validate", mode)
    assert result.returncode != 0
    assert message in result.stderr
    assert not (tmp_path / "dist/ha-validation.local.json").exists()
    assert not any("group create" in line for line in trace(tmp_path))


def test_provision_requires_validation_of_exact_templates(tmp_path):
    result = invoke(tmp_path, "& './scripts/06-ha.ps1' -Phase Provision -Approve")
    assert result.returncode != 0
    assert "Validate the exact HA templates" in result.stderr
    assert not any("group create" in line for line in trace(tmp_path))


@pytest.mark.parametrize("target,template", [
    ("Foundation", "ha-foundation"), ("Horizon", "horizon-ha"),
])
def test_validated_additive_provisioning_holds_then_releases_both_leases(tmp_path, target, template):
    result = invoke(tmp_path, (
        "& './scripts/06-ha.ps1' -Phase Validate; "
        f"& './scripts/06-ha.ps1' -Phase Provision -Target {target} -Approve"
    ))
    assert result.returncode == 0, result.stdout + result.stderr
    calls = trace(tmp_path)
    creates = [i for i, line in enumerate(calls) if "group create" in line]
    acquisitions = [i for i, line in enumerate(calls) if "lease acquire" in line]
    releases = [i for i, line in enumerate(calls) if "lease release" in line]
    assert len(creates) == 1 and len(acquisitions) == len(releases) == 2
    assert f"caldova-{template}" in calls[creates[0]]
    assert max(acquisitions) < min(creates) <= max(creates) < min(releases)
    assert not (tmp_path / "dist/ha-leases.local.json").exists()
    assert not (tmp_path / "dist/ha-foundation.local.json").exists()


def test_racing_benchmark_aborts_before_provision_and_releases_leases(tmp_path):
    result = invoke(tmp_path, (
        "& './scripts/06-ha.ps1' -Phase Validate; "
        "& './scripts/06-ha.ps1' -Phase Provision -Approve"
    ), "race")
    assert result.returncode != 0
    assert "began during HA preparation" in result.stderr
    assert not any("group create" in line for line in trace(tmp_path))
    assert len([line for line in trace(tmp_path) if "lease release" in line]) == 2


def test_unknown_remote_outcome_retains_exclusion_leases(tmp_path):
    result = invoke(tmp_path, (
        "& './scripts/06-ha.ps1' -Phase Validate; "
        "& './scripts/06-ha.ps1' -Phase Provision -Approve"
    ), "uncertain")
    assert result.returncode != 0
    assert "Unknown Azure deployment outcome" in result.stderr
    assert (tmp_path / "dist/ha-leases.local.json").exists()
    assert not any("lease release" in line for line in trace(tmp_path))


def test_validation_parameters_are_stable_across_powershell_processes(tmp_path):
    validated = invoke(tmp_path, "& './scripts/06-ha.ps1' -Phase Validate")
    assert validated.returncode == 0, validated.stderr
    provisioned = invoke(tmp_path, "& './scripts/06-ha.ps1' -Phase Provision -Approve")
    assert provisioned.returncode == 0, provisioned.stdout + provisioned.stderr
