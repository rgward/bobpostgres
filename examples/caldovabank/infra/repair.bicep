targetScope = 'resourceGroup'

@description('Explicitly approved operator IPv4 CIDR: /32, or separately approved shared-egress /24.')
@minLength(9)
@maxLength(18)
param operatorIpCidr string

var suffix = uniqueString(resourceGroup().id)
resource web 'Microsoft.Web/sites@2023-12-01' existing = {
  name: 'caldova-${suffix}'
}
resource appIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: 'caldova-app'
}
resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' existing = {
  name: 'cdb${suffix}'
}
resource horizon 'Microsoft.HorizonDB/clusters@2026-01-20-preview' existing = {
  name: 'caldova-bank-database'
}
resource vnet 'Microsoft.Network/virtualNetworks@2024-05-01' existing = {
  name: 'caldova-vnet'
}
resource workers 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = [for name in ['database', 'selfhost', 'horizon']: {
  name: 'caldova-${name}'
}]
// Do not re-PUT VMs or network resources: policy-managed settings must survive.
resource config 'Microsoft.Web/sites/config@2023-12-01' = {
  parent: web
  name: 'web'
  properties: {
    linuxFxVersion: 'PYTHON|3.12'
    alwaysOn: true
    minTlsVersion: '1.2'
    ftpsState: 'Disabled'
    appCommandLine: 'PYTHONPATH=/home/site/wwwroot/.python_packages/lib/site-packages python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips=127.0.0.1'
    ipSecurityRestrictionsDefaultAction: 'Deny'
    ipSecurityRestrictions: [
      { name: 'operator', ipAddress: operatorIpCidr, action: 'Allow', priority: 100 }
    ]
    scmIpSecurityRestrictionsUseMain: true
    scmIpSecurityRestrictionsDefaultAction: 'Deny'
  }
}
resource settings 'Microsoft.Web/sites/config@2023-12-01' = {
  parent: web
  name: 'appsettings'
  properties: {
    BLOB_URL: storage.properties.primaryEndpoints.blob
    AZURE_CLIENT_ID: appIdentity.properties.clientId
    APP_ORIGIN: 'https://${web.properties.defaultHostName}'
    APP_ACCESS_MODE: 'ip-restricted'
    SCM_DO_BUILD_DURING_DEPLOYMENT: 'false'
  }
}

output appUrl string = 'https://${web.properties.defaultHostName}'
output appName string = web.name
output operatorIpCidr string = operatorIpCidr
output storageName string = storage.name
output storageId string = storage.id
output vaultName string = 'cdb-dcsdempcnmyig'
output horizonId string = horizon.id
output poolId string = '${horizon.id}/pools/DefaultPool'
output vnetId string = vnet.id
output endpointSubnetId string = '${vnet.id}/subnets/endpoints'
output horizonWorkerPrincipalId string = workers[2].properties.principalId
output appPrincipalId string = appIdentity.properties.principalId
output operatorObjectId string = '6da7c2dd-8e2e-469f-a216-c384312e2a2d'
output workerPrincipalIds array = [for i in range(0, 3): workers[i].properties.principalId]
