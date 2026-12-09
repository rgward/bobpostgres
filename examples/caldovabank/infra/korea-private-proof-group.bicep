targetScope = 'subscription'

@allowed(['azure-sql', 'orcas-pmteam'])
param target string = 'azure-sql'

var selected = {
  'azure-sql': {
    group: 'caldovabank-krc-pl-rg'
    cluster: 'caldova-bank-krc-pl'
    deployment: 'caldova-krc-pl-allocation'
  }
  'orcas-pmteam': {
    group: 'caldovabank-krc-orcas-pl-rg'
    cluster: 'caldova-bank-krc-orcas-pl'
    deployment: 'caldova-krc-orcas-pl-allocation'
  }
}[target]

resource group 'Microsoft.Resources/resourceGroups@2024-03-01' = {
  name: selected.group
  location: 'koreacentral'
  tags: {
    demo: 'caldovabank'
    environment: 'koreacentral-private-proof'
    purpose: 'horizon-private-link-proof'
  }
}

module allocation 'korea-private-proof.bicep' = {
  name: selected.deployment
  scope: group
  params: {
    clusterName: selected.cluster
  }
}

output clusterId string = allocation.outputs.clusterId
output poolId string = allocation.outputs.poolId
