@allowed(['centralus', 'japaneast'])
param location string = 'centralus'
param clusterName string = 'caldova-bank-database'
@secure()
param administratorPassword string

resource horizon 'Microsoft.HorizonDB/clusters@2026-01-20-preview' = {
  name: clusterName
  location: location
  tags: { demo: 'caldovabank' }
  properties: {
    createMode: 'Default'
    administratorLogin: 'caldovaadmin'
    administratorLoginPassword: administratorPassword
    version: '17'
    vCores: 8
    replicaCount: 1
    network: {
      publicNetworkAccess: 'Enabled'
    }
    highAvailability: {
      mode: 'Disabled'
    }
  }
}

resource azureServices 'Microsoft.HorizonDB/clusters/pools/firewallRules@2026-01-20-preview' = {
  name: '${horizon.name}/DefaultPool/AllowAllAzureServicesAndResourcesWithinAzureIps'
  properties: {
    description: 'Allow Azure services - explicitly approved demo access'
    startIpAddress: '0.0.0.0'
    endIpAddress: '0.0.0.0'
  }
}

output horizonId string = horizon.id
output poolId string = '${horizon.id}/pools/DefaultPool'
