var location = 'koreacentral'
var clusterId = resourceId('Microsoft.HorizonDB/clusters', 'caldova-bank-krc-orcas-pl')

resource outboundIp 'Microsoft.Network/publicIPAddresses@2024-05-01' = {
  name: 'caldova-proof-egress-ip'
  location: location
  sku: { name: 'Standard' }
  properties: { publicIPAllocationMethod: 'Static' }
}
resource nat 'Microsoft.Network/natGateways@2024-05-01' = {
  name: 'caldova-proof-egress'
  location: location
  sku: { name: 'Standard' }
  properties: { publicIpAddresses: [{ id: outboundIp.id }] }
}
resource clientNsg 'Microsoft.Network/networkSecurityGroups@2024-05-01' = {
  name: 'caldova-proof-client-nsg'
  location: location
  properties: {
    securityRules: [{
      name: 'deny-inbound'
      properties: {
        priority: 100
        direction: 'Inbound'
        access: 'Deny'
        protocol: '*'
        sourceAddressPrefix: '*'
        sourcePortRange: '*'
        destinationAddressPrefix: '*'
        destinationPortRange: '*'
      }
    }]
  }
}
resource vnet 'Microsoft.Network/virtualNetworks@2024-05-01' = {
  name: 'caldova-proof-vnet'
  location: location
  properties: {
    addressSpace: { addressPrefixes: ['10.74.0.0/16'] }
    subnets: [
      {
        name: 'endpoints'
        properties: {
          addressPrefix: '10.74.1.0/24'
          privateEndpointNetworkPolicies: 'Disabled'
        }
      }
      {
        name: 'probe'
        properties: {
          addressPrefix: '10.74.2.0/24'
          natGateway: { id: nat.id }
          networkSecurityGroup: { id: clientNsg.id }
          delegations: [{
            name: 'aci'
            properties: { serviceName: 'Microsoft.ContainerInstance/containerGroups' }
          }]
        }
      }
    ]
  }
}
module endpoint 'private-endpoint.bicep' = {
  name: 'caldova-orcas-proof-endpoint-resources'
  params: {
    location: location
    horizonId: clusterId
    subnetId: '${vnet.id}/subnets/endpoints'
    vnetId: vnet.id
    groupId: 'caldova-bank-krc-orcas-pl'
    zoneName: 'privatelink.horizondb.azure.com'
    linkVnet: true
  }
}
