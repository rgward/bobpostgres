targetScope = 'resourceGroup'

param sshPublicKey string
param operatorObjectId string
param imageVersion string
param adminUsername string
@allowed(['10.74.3.5'])
param postgresAddress string = '10.74.3.5'

var location = 'koreacentral'
var tags = { Contact: 'Bob Ward', demo: 'caldovabank', purpose: 'orcas-pmteam-dashboard' }
var blobContributor = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'ba92f5b4-2d11-453d-a403-e96b0029c9fe')
var secretOfficer = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'b86a8fe4-44ce-4948-aee5-eccb2c155cd7')
var reader = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'acdd72a7-3385-48ef-bd42-f606fba81ae7')

resource identities 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = [for name in [
  'caldova-orcas-dashboard-app'
  'caldova-orcas-dashboard-workers'
  'caldova-orcas-dashboard-horizon'
  'caldova-orcas-dashboard-monitor'
]: {
  name: name
  location: location
  tags: tags
}]

resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: 'cdborcaspmteam'
  location: location
  tags: tags
  sku: { name: 'Standard_LRS' }
  kind: 'StorageV2'
  properties: {
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
    allowBlobPublicAccess: false
    allowSharedKeyAccess: false
    defaultToOAuthAuthentication: true
  }
}
resource blobs 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' = {
  parent: storage
  name: 'default'
}
resource control 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: blobs
  name: 'control'
  properties: { publicAccess: 'None' }
}
resource controlAccess 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for i in range(0, 4): {
  name: guid(control.id, identities[i].id, blobContributor)
  scope: control
  properties: { principalId: identities[i].properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: blobContributor }
}]
resource operatorControl 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(control.id, operatorObjectId, blobContributor)
  scope: control
  properties: { principalId: operatorObjectId, principalType: 'User', roleDefinitionId: blobContributor }
}
resource operatorDelegation 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(storage.id, operatorObjectId, 'db58b8e5-c6ad-4a2a-8342-4190687cbf4a')
  scope: storage
  properties: {
    principalId: operatorObjectId
    principalType: 'User'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'db58b8e5-c6ad-4a2a-8342-4190687cbf4a')
  }
}
resource inventoryAccess 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for i in range(1, 2): {
  name: guid(resourceGroup().id, identities[i].id, reader)
  properties: { principalId: identities[i].properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: reader }
}]
resource vault 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: 'cdb-orcas-pmteam'
  location: location
  tags: tags
  properties: {
    tenantId: tenant().tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
    enablePurgeProtection: true
    softDeleteRetentionInDays: 90
    accessPolicies: []
  }
}
resource operatorSecrets 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(vault.id, operatorObjectId, secretOfficer)
  scope: vault
  properties: { principalId: operatorObjectId, principalType: 'User', roleDefinitionId: secretOfficer }
}
resource subnet 'Microsoft.Network/virtualNetworks/subnets@2024-05-01' existing = {
  name: 'caldova-proof-vnet/bare-client'
}
resource postgresNsg 'Microsoft.Network/networkSecurityGroups@2024-05-01' existing = {
  name: 'caldova-bare-pg-nsg'
}
resource postgresRunnerAccess 'Microsoft.Network/networkSecurityGroups/securityRules@2024-05-01' = {
  parent: postgresNsg
  name: 'dashboard-postgres-runner'
  properties: {
    priority: 141
    direction: 'Inbound'
    access: 'Allow'
    protocol: 'Tcp'
    sourceAddressPrefix: '${postgresAddress}/32'
    sourcePortRange: '*'
    destinationAddressPrefixes: ['10.74.4.4', '10.74.4.5']
    destinationPortRange: '5432'
  }
}
resource nic 'Microsoft.Network/networkInterfaces@2024-05-01' = {
  name: 'caldova-orcas-postgres-runner-nic'
  location: location
  tags: tags
  properties: {
    ipConfigurations: [{
      name: 'private'
      properties: { privateIPAllocationMethod: 'Static', privateIPAddress: postgresAddress, subnet: { id: subnet.id } }
    }]
  }
}
resource runner 'Microsoft.Compute/virtualMachines@2024-11-01' = {
  name: 'caldova-orcas-postgres-runner'
  location: location
  zones: ['3']
  tags: tags
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${identities[1].id}': {} } }
  properties: {
    hardwareProfile: { vmSize: 'Standard_E8s_v6' }
    osProfile: {
      computerName: 'caldova-orcas-postgres'
      adminUsername: adminUsername
      linuxConfiguration: {
        disablePasswordAuthentication: true
        ssh: { publicKeys: [{ path: '/home/${adminUsername}/.ssh/authorized_keys', keyData: sshPublicKey }] }
      }
    }
    storageProfile: {
      diskControllerType: 'NVMe'
      imageReference: { publisher: 'Canonical', offer: 'ubuntu-24_04-lts', sku: 'server', version: imageVersion }
      osDisk: { createOption: 'FromImage', diskSizeGB: 64, managedDisk: { storageAccountType: 'Premium_LRS' } }
    }
    networkProfile: { networkInterfaces: [{ id: nic.id }] }
  }
}
resource plan 'Microsoft.Web/serverfarms@2023-12-01' = {
  name: 'caldova-orcas-dashboard-plan'
  location: location
  tags: tags
  kind: 'linux'
  sku: { name: 'B1', tier: 'Basic', capacity: 1 }
  properties: { reserved: true }
}
resource app 'Microsoft.Web/sites@2023-12-01' = {
  name: 'caldova-bank-orcas-dashboard'
  location: location
  tags: tags
  kind: 'app,linux'
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${identities[0].id}': {} } }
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
        { name: 'BLOB_URL', value: 'https://${storage.name}.blob.${environment().suffixes.storage}' }
        { name: 'AZURE_CLIENT_ID', value: identities[0].properties.clientId }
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
output appIdentityId string = identities[0].id
output dashboardUrl string = 'https://${app.properties.defaultHostName}/dashboard'
