# Campsites App Service infrastructure

`main.bicep` and `main.parameters.json` define the app deployment.
`bicepconfig.json` configures Bicep tooling; [modules](modules/README.MD) contains
the App Service module.

Use the deployment script and approval sequence in the
[app guide](../README.md). Keep environment-specific secrets out of parameter
files; the documented Azure database connection uses managed identity.
