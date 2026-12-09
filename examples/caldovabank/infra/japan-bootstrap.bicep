targetScope = 'subscription'

@allowed(['japaneast'])
param location string = 'japaneast'
@allowed(['caldovabank-jpe-rg'])
param resourceGroupName string = 'caldovabank-jpe-rg'
@allowed(['cdb-jpe2-bobward'])
param vaultName string = 'cdb-jpe2-bobward'
@allowed(['6da7c2dd-8e2e-469f-a216-c384312e2a2d'])
param operatorObjectId string = '6da7c2dd-8e2e-469f-a216-c384312e2a2d'

resource group 'Microsoft.Resources/resourceGroups@2024-03-01' = {
  name: resourceGroupName
  location: location
  tags: { demo: 'caldovabank', environment: 'japaneast', preserveCentralUs: 'true' }
}
module credentials 'japan-vault.bicep' = {
  name: 'caldova-jpe-credentials'
  scope: group
  params: {
    location: location
    vaultName: vaultName
    operatorObjectId: operatorObjectId
  }
}
output resourceGroupId string = group.id
output vaultId string = credentials.outputs.vaultId
