targetScope = 'resourceGroup'

@allowed(['japaneast', 'koreacentral', 'australiaeast'])
param location string = 'japaneast'
@allowed(['caldova-bank-jpe', 'caldova-bank-krc', 'caldova-bank-aue'])
param clusterName string = 'caldova-bank-jpe'
@secure()
param administratorPassword string

resource cluster 'Microsoft.HorizonDb/clusters@2026-10-01-preview' = {
  name: clusterName
  location: location
  tags: { demo: 'caldovabank', environment: location }
  properties: {
    postgreSqlVersion: '17'
    network: { publicAccess: 'Enabled' }
  }
}

resource pool 'Microsoft.HorizonDb/clusters/pools@2026-10-01-preview' = {
  parent: cluster
  name: 'DefaultPool'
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
      parameterGroupResourceId: subscriptionResourceId('Microsoft.HorizonDb/locations/parameterGroups', location, 'default_pg17')
      applyMethod: 'Immediate'
    }
  }
}

resource passwordAuthentication 'Microsoft.HorizonDb/clusters/authentications@2026-10-01-preview' = {
  parent: cluster
  name: 'passwordMethod'
  properties: {
    state: 'Enabled'
    administratorLogin: 'caldovaadmin'
    administratorLoginPassword: administratorPassword
  }
  dependsOn: [pool]
}

resource azureServices 'Microsoft.HorizonDb/clusters/pools/firewallRules@2026-10-01-preview' = {
  parent: pool
  name: 'AllowAllAzureServicesAndResourcesWithinAzureIps'
  properties: {
    description: 'Allow Azure services - explicitly approved demo access'
    startIpAddress: '0.0.0.0'
    endIpAddress: '0.0.0.0'
  }
}

output horizonId string = cluster.id
output poolId string = pool.id
