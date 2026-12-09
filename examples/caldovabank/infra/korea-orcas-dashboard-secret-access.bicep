targetScope = 'resourceGroup'

resource vault 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: 'cdb-orcas-pmteam'
}
resource selfhost 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: 'caldova-orcas-dashboard-workers'
}
resource horizon 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: 'caldova-orcas-dashboard-horizon'
}
resource selfhostSecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' existing = {
  parent: vault
  name: 'db-password'
}
resource horizonSecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' existing = {
  parent: vault
  name: 'horizon-db-password'
}
var secretReader = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '4633458b-17de-408a-b874-0445c86b69e6')
resource selfhostAccess 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(selfhostSecret.id, selfhost.id, secretReader)
  scope: selfhostSecret
  properties: { principalId: selfhost.properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: secretReader }
}
resource horizonAccess 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(horizonSecret.id, horizon.id, secretReader)
  scope: horizonSecret
  properties: { principalId: horizon.properties.principalId, principalType: 'ServicePrincipal', roleDefinitionId: secretReader }
}
