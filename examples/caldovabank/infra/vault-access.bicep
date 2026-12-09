targetScope = 'resourceGroup'

@minLength(3)
@maxLength(3)
param principalIds string[]
@minLength(3)
@maxLength(3)
param assignmentKeys string[] = principalIds
param vaultName string = 'cdb-dcsdempcnmyig'

resource vault 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: vaultName
}
var secretRole = subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '4633458b-17de-408a-b874-0445c86b69e6')

resource vaultRoles 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (principalId, i) in principalIds: {
  name: guid(vault.id, assignmentKeys[i], secretRole)
  scope: vault
  properties: {
    principalId: principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: secretRole
  }
}]
