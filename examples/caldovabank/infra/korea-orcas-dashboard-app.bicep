targetScope = 'resourceGroup'

param operatorObjectId string

resource plan 'Microsoft.Web/serverfarms@2023-12-01' existing = {
  name: 'caldova-orcas-dashboard-plan'
}
resource identity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: 'caldova-orcas-dashboard-app'
}
resource app 'Microsoft.Web/sites@2023-12-01' = {
  name: 'caldova-bank-orcas-dashboard'
  location: 'koreacentral'
  tags: { Contact: 'Bob Ward', demo: 'caldovabank', purpose: 'orcas-pmteam-dashboard' }
  kind: 'app,linux'
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${identity.id}': {} } }
  properties: {
    serverFarmId: plan.id
    httpsOnly: true
    publicNetworkAccess: 'Enabled'
    siteConfig: {
      linuxFxVersion: 'PYTHON|3.12'
      alwaysOn: true
      minTlsVersion: '1.2'
      scmMinTlsVersion: '1.2'
      ftpsState: 'Disabled'
      ipSecurityRestrictions: [{ name: 'deny-until-auth-verified', action: 'Deny', ipAddress: '0.0.0.0/0', priority: 100 }]
      ipSecurityRestrictionsDefaultAction: 'Deny'
      scmIpSecurityRestrictionsUseMain: true
      scmIpSecurityRestrictionsDefaultAction: 'Deny'
      appCommandLine: 'python -m uvicorn app.main:app --host 0.0.0.0 --port 8000'
      appSettings: [
        { name: 'BANK_ENVIRONMENT', value: 'orcas-pmteam' }
        { name: 'COMPARISON_TOPOLOGY', value: 'multi-zone-ha' }
        { name: 'BLOB_URL', value: 'https://cdborcaspmteam.blob.${environment().suffixes.storage}' }
        { name: 'AZURE_CLIENT_ID', value: identity.properties.clientId }
        { name: 'APP_ACCESS_MODE', value: 'entra' }
        { name: 'APP_ALLOWED_OBJECT_ID', value: operatorObjectId }
        { name: 'APP_TENANT_ID', value: tenant().tenantId }
        { name: 'APP_ORIGIN', value: 'https://caldova-bank-orcas-dashboard.azurewebsites.net' }
        { name: 'SCM_DO_BUILD_DURING_DEPLOYMENT', value: 'true' }
      ]
    }
  }
}
resource ftp 'Microsoft.Web/sites/basicPublishingCredentialsPolicies@2023-12-01' = {
  parent: app
  name: 'ftp'
  properties: { allow: false }
}
resource scm 'Microsoft.Web/sites/basicPublishingCredentialsPolicies@2023-12-01' = {
  parent: app
  name: 'scm'
  properties: { allow: false }
}
