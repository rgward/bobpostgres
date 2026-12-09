# Logistics lifecycle scripts

Numbered PowerShell entry points cover preflight, cluster deployment, firewall
access, connection discovery, app installation/startup/tests, cluster checks,
workload generation, and teardown.

`Get-CaldovaDatabasePassword.ps1`, `Invoke-CaldovaDatabase.py`, and
`Test-AzurePrerequisites.ps1` support credential retrieval, SQL execution, and
prerequisite checks.

Follow the [Logistics guide](../README.md) for working directory, parameters,
and approval switches. Preflight can repair resources and data; teardown removes
resources. Keep local credentials and endpoint state out of Git.
