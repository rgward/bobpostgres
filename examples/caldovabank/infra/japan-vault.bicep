targetScope = 'resourceGroup'

@allowed(['japaneast', 'koreacentral', 'australiaeast'])
param location string = 'japaneast'
@allowed(['cdb-jpe2-bobward', 'cdb-krc-bobward', 'cdb-krc2-bobward', 'cdb-aue-bobward'])
param vaultName string = 'cdb-jpe2-bobward'
param operatorObjectId string

resource vault 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: vaultName
  location: location
  tags: { demo: 'caldovabank', environment: location }
  properties: {
    tenantId: tenant().tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
    enablePurgeProtection: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 90
    enabledForTemplateDeployment: true
    accessPolicies: []
  }
}
resource operatorSecretAccess 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(vault.id, operatorObjectId, 'secrets-officer')
  scope: vault
  properties: {
    principalId: operatorObjectId
    principalType: 'User'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'b86a8fe4-44ce-4948-aee5-eccb2c155cd7')
  }
}
output vaultId string = vault.id
