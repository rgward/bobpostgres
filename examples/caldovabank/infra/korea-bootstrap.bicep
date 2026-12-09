targetScope = 'subscription'

@allowed(['koreacentral', 'australiaeast'])
param environment string = 'koreacentral'

var scopes = {
  koreacentral: { group: 'caldovabank-krc-rg', vault: 'cdb-krc2-bobward', code: 'krc' }
  australiaeast: { group: 'caldovabank-aue-rg', vault: 'cdb-aue-bobward', code: 'aue' }
}
var selected = scopes[environment]

resource group 'Microsoft.Resources/resourceGroups@2024-03-01' = {
  name: selected.group
  location: environment
  tags: { demo: 'caldovabank', environment: environment, purpose: 'horizon-allocation-proof' }
}

module credentials 'japan-vault.bicep' = {
  name: 'caldova-${selected.code}-credentials'
  scope: group
  params: {
    location: environment
    vaultName: selected.vault
    operatorObjectId: '6da7c2dd-8e2e-469f-a216-c384312e2a2d'
  }
}

output resourceGroupId string = group.id
output vaultId string = credentials.outputs.vaultId
