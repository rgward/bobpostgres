targetScope = 'resourceGroup'

resource lb 'Microsoft.Network/loadBalancers@2024-05-01' existing = {
  name: 'caldova-postgres-ha'
}
resource databases 'Microsoft.Network/loadBalancers/backendAddressPools@2024-05-01' = {
  parent: lb
  name: 'databases'
  properties: {
    loadBalancerBackendAddresses: [for (ip, i) in ['10.42.1.4', '10.42.1.5']: {
      name: 'database-${i}'
      properties: {
        ipAddress: ip
        virtualNetwork: { id: resourceId('Microsoft.Network/virtualNetworks', 'caldova-vnet') }
      }
    }]
  }
}
