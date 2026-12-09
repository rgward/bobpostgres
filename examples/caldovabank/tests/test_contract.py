import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_lifecycle_files_and_explicit_safety_guards():
    names = ("00-preflight", "01-build", "02-deploy", "03-run", "04-stop", "05-open", "99-reset")
    for name in names:
        script = (ROOT / f"scripts/{name}.ps1").read_text()
        assert "0efc44aa-c965-420f-aac4-fff305dbcc97" in script
        assert "caldovabank-rg" in script
    deploy = (ROOT / "scripts/02-deploy.ps1").read_text()
    reset = (ROOT / "scripts/99-reset.ps1").read_text()
    assert "if (-not $Approve)" in deploy
    assert "'Allocate','Create','Bootstrap','Seed','Reinitialize','Verify'" in deploy
    assert "$Confirmation -cne 'caldovabank-rg/caldova_bank'" in deploy
    assert "regional capabilities are not allocation proof" in deploy
    assert "caldovabank-rg/caldova_bank" in reset
    assert "-not $Approve" in reset
    assert not (ROOT / "azure.yaml").exists()


def test_no_sample_metrics_and_theme_colors_only_tokens():
    js = (ROOT / "app/static/dashboard.js").read_text()
    assert "Math.random" not in js and "mock" not in js.lower()
    css = (ROOT / "app/static/theme.css").read_text(encoding="utf-8")
    assert "--cp-metrics: #174a78;" in css
    assert "--cp-metrics-pg: #a9d7ff;" in css
    assert "--cp-metrics-hz: #70f0a6;" in css
    components = css[css.index("* { box-sizing"):]
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(|hsla?\(", components)
    assert "var(--cp-accent)" in components


def test_workload_banking_statement_order_and_direct_backend_loop():
    schema = (ROOT / "workloads/schema.sql").read_text()
    banking = (ROOT / "workloads/banking.sql").read_text()
    assert "UNLOGGED" not in schema
    for table in ("accounts", "branches", "tellers", "history"):
        assert f"CREATE TABLE IF NOT EXISTS pgbench_{table}" in schema
    assert "SELECT abalance FROM pgbench_accounts" in banking
    assert "run_id uuid" not in schema and "warmup boolean" not in schema
    measured = (ROOT / "app/pgbench.py").read_text()
    assert '"--builtin=tpcb-like"' in measured and "subprocess.Popen" in measured
    assert "http.client" not in measured and "requests." not in measured
    assert not (ROOT / "app/loadgen.py").exists()
    assert not (ROOT / "app/shipping_api.py").exists()


def test_python_deployment_extracts_prebuilt_linux_zip_instead_of_mounting_package():
    main = (ROOT / "infra/main.bicep").read_text()
    assert "WEBSITE_RUN_FROM_PACKAGE" not in main
    assert "SCM_DO_BUILD_DURING_DEPLOYMENT: 'false'" in main
    assert "PYTHONPATH=/home/site/wwwroot/.python_packages/lib/site-packages" in main
    assert "python -m uvicorn app.main:app" in main


def test_infra_has_no_public_vm_ssh_or_general_internet_db_rule():
    vm = (ROOT / "infra/vm.bicep").read_text()
    main = (ROOT / "infra/main.bicep").read_text()
    assert "publicIPAddress" not in vm
    horizon = (ROOT / "infra/horizon.bicep").read_text()
    assert "clusters/pools/firewallRules@2026-01-20-preview" in horizon
    assert "startIpAddress: '0.0.0.0'" in horizon
    assert "endIpAddress: '0.0.0.0'" in horizon
    assert "0.0.0.0/0" not in horizon
    assert "replicaCount: 1" in horizon
    assert "10.42.2.4/32" in main
    assert "0.0.0.0/0" not in main
    assert "content: __LOADER__" in (ROOT / "infra/cloud-init.yml").read_text()


def test_approved_central_us_workload_preserves_existing_credentials_vault():
    for name in ("main", "horizon", "private-endpoint"):
        template = (ROOT / f"infra/{name}.bicep").read_text()
        regions = {
            "main": "@allowed(['centralus', 'japaneast', 'koreacentral', 'australiaeast'])",
            "horizon": "@allowed(['centralus', 'japaneast'])",
            "private-endpoint": "@allowed(['centralus', 'japaneast', 'koreacentral'])",
        }[name]
        assert regions in template
        assert "param location string = 'centralus'" in template
    main = (ROOT / "infra/main.bicep").read_text()
    vault = main[main.index("resource vault "):main.index("resource identities ")]
    assert "existing = {" in vault
    assert "param credentialsVaultName string = 'cdb-dcsdempcnmyig'" in main
    assert "param credentialsVaultResourceGroup string = 'caldovabank-rg'" in main
    assert "name: credentialsVaultName" in vault
    assert "resourceGroup(credentialsVaultSubscriptionId, credentialsVaultResourceGroup)" in vault
    assert "location:" not in vault and "properties:" not in vault
    credentials = (ROOT / "infra/credentials.bicep").read_text()
    assert "existing = {" in credentials and "properties:" not in credentials
    assert "module vaultAccess 'vault-access.bicep'" in main
    assert "param clusterName string = 'caldova-bank-database'" in main
    horizon = (ROOT / "infra/horizon.bicep").read_text()
    assert "param clusterName string = 'caldova-bank-database'" in horizon
    deploy = (ROOT / "scripts/02-deploy.ps1").read_text()
    assert "/clusters/caldova-bank-database\"" in deploy
    assert "'caldova-bank-database-allocation'" in deploy
    assert deploy.index("if ($cluster.Count)") < deploy.index("$credentials = Get-CredentialsVault")
    assert "'dist/credentials.json'" not in deploy
    for name in ("bootstrap", "database", "discovery"):
        code = (ROOT / f"app/{name}.py").read_text()
        assert "current()" in code
        assert '"westus3"' not in code


def test_horizon_uses_portal_request_format_with_eight_core_primary_and_azure_access():
    horizon = (ROOT / "infra/horizon.bicep").read_text()
    assert "Microsoft.HorizonDB/clusters@2026-01-20-preview" in horizon
    assert "name: clusterName" in horizon
    assert "createMode: 'Default'" in horizon
    assert "version: '17'" in horizon
    assert "vCores: 8" in horizon
    assert "replicaCount: 1" in horizon
    assert "publicNetworkAccess: 'Enabled'" in horizon
    assert "highAvailability:" in horizon and "mode: 'Disabled'" in horizon
    assert "processorType" not in horizon and "zonePlacementPolicy" not in horizon
    deploy = (ROOT / "scripts/02-deploy.ps1").read_text()
    discovery = (ROOT / "app/discovery.py").read_text()
    for reader in (deploy, discovery):
        assert "2026-01-20-preview" in reader
        assert "2026-05-01-preview" not in reader
