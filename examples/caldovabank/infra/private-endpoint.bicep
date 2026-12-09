@allowed(['centralus', 'japaneast', 'koreacentral'])
param location string = 'centralus'
param horizonId string
param subnetId string
param vnetId string
@description('Observed privateLinkResources groupId, not an invented default.')
param groupId string
@description('Observed privateLinkResources requiredZoneNames, not an invented default.')
param zoneName string
@description('Disable the VNet link while staging and verifying a new endpoint.')
param linkVnet bool = true

resource zone 'Microsoft.Network/privateDnsZones@2020-06-01' = {
  name: zoneName
  location: 'global'
}
resource link 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2020-06-01' = if (linkVnet) {
  parent: zone
  name: 'caldova-horizon'
  location: 'global'
  properties: { registrationEnabled: false, virtualNetwork: { id: vnetId } }
}
resource endpoint 'Microsoft.Network/privateEndpoints@2024-05-01' = {
  name: 'caldova-horizon'
  location: location
  properties: {
    subnet: { id: subnetId }
    privateLinkServiceConnections: [{ name: 'horizon', properties: { privateLinkServiceId: horizonId, groupIds: [groupId] } }]
  }
}
resource dns 'Microsoft.Network/privateEndpoints/privateDnsZoneGroups@2024-05-01' = {
  parent: endpoint
  name: 'default'
  properties: { privateDnsZoneConfigs: [{ name: 'horizon', properties: { privateDnsZoneId: zone.id } }] }
}
