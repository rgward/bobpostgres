# Demo 3 setup scripts

`00-preflight.ps1` orchestrates readiness checks and safe repairs.
`01-provision-foundry.ps1` and `02-enable-horizondb-extensions.ps1` support model
and database extension setup. `Invoke-Demo3Pipeline.py` handles pipeline operations.

Follow the [Demo 3 guide](../README.md) from the demo folder. Billable Foundry
provisioning and HorizonDB parameter changes require the documented
`-ApproveProvisioning` switch. Credentials are obtained at runtime.
