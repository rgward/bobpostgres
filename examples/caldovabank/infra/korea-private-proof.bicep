targetScope = 'resourceGroup'

@allowed(['caldova-bank-krc-pl', 'caldova-bank-krc-orcas-pl'])
param clusterName string = 'caldova-bank-krc-pl'

resource cluster 'Microsoft.HorizonDb/clusters@2026-10-01-preview' = {
  name: clusterName
  location: 'koreacentral'
  tags: {
    demo: 'caldovabank'
    environment: 'koreacentral-private-proof'
    creationApiVersion: '2026-10-01-preview'
  }
  properties: {
    creationMode: 'Create'
    postgreSqlVersion: '17'
    network: { publicAccess: 'Disabled' }
  }
}

resource pool 'Microsoft.HorizonDb/clusters/pools@2026-10-01-preview' = {
  parent: cluster
  name: 'benchmark'
  properties: {
    computeModel: {
      type: 'Provisioned'
      computeProcessor: 'Intel'
      computeGeneration: 1
      vCores: 8
    }
    nodeCount: 2
    highAvailability: { mode: 'ZoneRedundant' }
    parameterGroup: {
      parameterGroupResourceId: subscriptionResourceId('Microsoft.HorizonDb/locations/parameterGroups', 'koreacentral', 'default_pg17')
      applyMethod: 'Immediate'
    }
  }
}

output clusterId string = cluster.id
output poolId string = pool.id
