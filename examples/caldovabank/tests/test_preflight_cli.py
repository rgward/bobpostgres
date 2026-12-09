"""Offline PowerShell tests: PATH points only the az command at a local fixture."""
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(
    os.name != "nt" or not shutil.which("pwsh"),
    reason="Windows cmd fixture exercises the Windows Azure CLI process tree",
)


def invoke(tmp_path, mode, command_limit=10, budget=45):
    env = dict(os.environ)
    env["PATH"] = str(ROOT / "tests/fixtures") + os.pathsep + env["PATH"]
    env["CALDOVA_FAKE_AZ_MODE"] = mode
    env["CALDOVA_FAKE_AZ_TRACE"] = str(tmp_path / "trace.txt")
    env["CALDOVA_FAKE_AZ_PID"] = str(tmp_path / "owned-child.pid")
    exists = "$true" if mode in ("existing-group", "rbac-denied", "rbac-union", "quota-short") else "$false"
    # Capture success stream within PowerShell, separately from Write-Host stream 6.
    command = (
        "$ErrorActionPreference='Stop'; "
        f"$json = & './scripts/00-preflight.ps1' -CommandTimeoutSeconds {command_limit} "
        f"-TimeoutSeconds {budget}; "
        "$r = $json | ConvertFrom-Json -Depth 50; "
        f"if ($r.resourceGroupExists -ne {exists} -or $r.deployed -or $r.readyForBenchmark -or -not $r.readOnly) {{ throw 'Bad report' }}; "
        "Write-Output ('REPORT:' + ($r | ConvertTo-Json -Depth 50 -Compress)); "
        "Write-Output 'JSON_SUCCESS_STREAM_VALID'"
    )
    begin = time.monotonic()
    result = subprocess.run(
        ["pwsh", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command", command],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=35,
    )
    return result, time.monotonic() - begin


def test_preflight_progress_preserves_json_success_stream(tmp_path):
    result, _ = invoke(tmp_path, "success")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "JSON_SUCCESS_STREAM_VALID" in result.stdout
    assert "[preflight] account show" in result.stdout
    assert "Resource group exists: False" in result.stdout
    calls = (tmp_path / "trace.txt").read_text().splitlines()
    assert calls == ["account show", "group exists", "vm list-skus", "vm list-usage", "rest --method"]


@pytest.mark.parametrize("deployed,expected", [
    ("'multi-zone-ha'", "multi-zone-ha"), ("'single-primary'", "single-primary"),
    ("$null", "single-primary"), ("'unknown'", None),
])
def test_readonly_readiness_uses_deployed_topology_and_restores_environment(tmp_path, deployed, expected):
    source = (ROOT / "scripts" / "00-preflight.ps1").read_text()
    block = source[source.index("    $topology = Invoke-Az"):source.index("    $live = $raw")]
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / "readiness.py").write_text(
        "import os\nprint(os.environ['COMPARISON_TOPOLOGY'])\n",
    )
    python = sys.executable.replace("'", "''")
    command = (
        "$ErrorActionPreference='Stop';"
        f"$script:Root='{tmp_path}';$python='{python}';"
        "$outputs=@{appName=@{value='fixture'};storageName=@{value='fixture'}};"
        f"function Invoke-Az {{param($Arguments,[switch]$Json);return {deployed}}};"
        "$env:COMPARISON_TOPOLOGY='original';$blocked=$false;try {" + block +
        "}catch{$blocked=$true};"
        "if($env:COMPARISON_TOPOLOGY -ne 'original'){throw 'Environment not restored'};"
    )
    command += (
        "if(-not $blocked){throw 'Unknown topology accepted'};"
        if expected is None else
        f"if($blocked -or $raw -ne '{expected}'){{throw 'Incorrect readiness topology'}};"
    )
    result = subprocess.run(["pwsh", "-NoProfile", "-Command", command],
                            capture_output=True, text=True, timeout=20)
    assert result.returncode == 0, result.stdout + result.stderr


def test_preflight_failing_cli_stops_before_next_query(tmp_path):
    result, _ = invoke(tmp_path, "failure")
    assert result.returncode != 0
    assert "FAILED: vm list-skus, exit 7" in result.stdout
    assert (tmp_path / "trace.txt").read_text().splitlines() == [
        "account show", "group exists", "vm list-skus",
    ]


def report(result):
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(next(line[7:] for line in result.stdout.splitlines() if line.startswith("REPORT:")))


def test_preflight_existing_group_without_foundation_is_explicitly_undeployed(tmp_path):
    observed = report(invoke(tmp_path, "existing-group")[0])
    assert observed["foundationDeployed"] is False
    assert observed["blockers"]
    assert all(message.startswith("Undeployed:") for message in observed["blockers"])
    assert "Only deployment listing" not in observed["blockers"]


def test_preflight_checks_quota_when_group_exists_but_foundation_does_not(tmp_path):
    observed = report(invoke(tmp_path, "quota-short")[0])
    assert "Insufficient/unknown VM quota cores" in observed["blockers"]


def test_preflight_reports_missing_builtin_role_assignment_permission(tmp_path):
    observed = report(invoke(tmp_path, "rbac-denied")[0])
    messages = "; ".join(observed["blockers"])
    assert "Microsoft.Authorization/roleAssignments/write" in messages
    assert "Microsoft.Authorization/roleDefinitions/write" not in messages


def test_preflight_accepts_required_actions_granted_by_another_role(tmp_path):
    observed = report(invoke(tmp_path, "rbac-union")[0])
    assert observed["blockers"]
    assert all(message.startswith("Undeployed:") for message in observed["blockers"])


def test_legacy_workload_scope_is_rejected_before_any_azure_query(tmp_path):
    trace = tmp_path / "trace.txt"
    env = dict(os.environ)
    env["PATH"] = str(ROOT / "tests/fixtures") + os.pathsep + env["PATH"]
    env["CALDOVA_FAKE_AZ_TRACE"] = str(trace)
    result = subprocess.run(
        ["pwsh", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command",
         "& './scripts/00-preflight.ps1' "
         "-SubscriptionId 5c5037e5-d3f1-4e7b-b3a9-f6bf94902b30 -ResourceGroup caldovabank-probe-rg"],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=10,
    )
    assert result.returncode != 0
    assert "scoped exclusively to AzureSQL_bobward" in result.stderr
    assert not trace.exists()


@pytest.mark.parametrize(
    ("phase", "mode", "message", "calls"),
    [
        ("Create", "rbac-denied", "Missing foundation permission:",
         ["rest --method"] * 3),
        ("Allocate", "existing-group", "Cluster already exists.",
         ["account show", "ad signed-in-user", "group exists", "resource list"]),
    ],
)
def test_deployment_guards_stop_before_any_cloud_write(tmp_path, phase, mode, message, calls):
    trace = tmp_path / "trace.txt"
    env = dict(os.environ)
    env["PATH"] = str(ROOT / "tests/fixtures") + os.pathsep + env["PATH"]
    env["CALDOVA_FAKE_AZ_MODE"] = mode
    env["CALDOVA_FAKE_AZ_TRACE"] = str(trace)
    result = subprocess.run(
        ["pwsh", "-NoLogo", "-NoProfile", "-NonInteractive", "-Command",
         f"& './scripts/02-deploy.ps1' -Phase {phase} -Approve"],
        cwd=ROOT, env=env, capture_output=True, text=True, timeout=20,
    )
    assert result.returncode != 0
    assert message in result.stderr
    assert trace.read_text().splitlines() == calls


def test_preflight_overall_budget_fails_before_another_query(tmp_path):
    result, elapsed = invoke(tmp_path, "success", command_limit=10, budget=1)
    assert result.returncode != 0
    assert "Preflight overall timeout" in result.stderr
    assert elapsed < 8
    assert not (tmp_path / "trace.txt").exists()


def test_preflight_timeout_kills_only_owned_tree_and_fails(tmp_path):
    result, elapsed = invoke(tmp_path, "timeout", command_limit=3, budget=20)
    assert result.returncode != 0
    assert "TIMED OUT: vm list-skus" in result.stdout
    assert "Azure CLI timeout" in result.stderr
    assert elapsed < 18
    assert (tmp_path / "trace.txt").read_text().splitlines() == [
        "account show", "group exists", "vm list-skus",
    ]
    pid = int((tmp_path / "owned-child.pid").read_text())
    check = subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-Command",
         f"if (Get-Process -Id {pid} -ErrorAction SilentlyContinue) {{ exit 1 }}; exit 0"],
        capture_output=True, timeout=10,
    )
    assert check.returncode == 0, "Owned sleeping descendant survived timeout"
