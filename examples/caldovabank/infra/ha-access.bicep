targetScope = 'resourceGroup'
@allowed(['centralus', 'japaneast', 'koreacentral'])
param location string = 'centralus'
param vaultName string = 'cdb-dcsdempcnmyig'
param storageName string = 'cdbdcsdempcnmyig'

var nodes = ['standby', 'quorum']
var secretsRole = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '4633458b-17de-408a-b874-0445c86b69e6')
var readerRole = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'acdd72a7-3385-48ef-bd42-f606fba81ae7')
var blobReaderRole = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '2a2b9908-6ea1-4ae2-8e65-a410df84e7d1')
var blobWriterRole = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'ba92f5b4-2d11-453d-a403-e96b0029c9fe')

resource identities 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = [for node in nodes: {
  name: 'caldova-ha-${node}'
  location: location
}]
resource vault 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: vaultName
}
resource bundles 'Microsoft.KeyVault/vaults/secrets@2023-07-01' existing = [for node in nodes: {
  parent: vault
  name: 'ha-${node}'
}]
resource secretAccess 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (node, i) in nodes: {
  name: guid(bundles[i].id, identities[i].id, secretsRole)
  scope: bundles[i]
  properties: { principalId: identities[i].properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: secretsRole }
}]
resource storage 'Microsoft.Storage/storageAccounts@2023-05-01' existing = {
  name: storageName
}
resource blob 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' existing = {
  parent: storage
  name: 'default'
}
resource packages 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' existing = {
  parent: blob
  name: 'packages'
}
resource control 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' existing = {
  parent: blob
  name: 'control'
}
resource packageReaders 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (node, i) in nodes: {
  name: guid(packages.id, identities[i].id, blobReaderRole)
  scope: packages
  properties: { principalId: identities[i].properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: blobReaderRole }
}]
resource reporterWriter 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(control.id, identities[0].id, blobWriterRole)
  scope: control
  properties: { principalId: identities[0].properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: blobWriterRole }
}
resource reporterReader 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(resourceGroup().id, identities[0].id, readerRole)
  properties: { principalId: identities[0].properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: readerRole }
}

output standbyIdentityId string = identities[0].id
output standbyClientId string = identities[0].properties.clientId
output quorumIdentityId string = identities[1].id
output quorumClientId string = identities[1].properties.clientId
