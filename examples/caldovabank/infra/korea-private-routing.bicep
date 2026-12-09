@description('Canonical writer parent zone observed for the existing Korea cluster.')
@allowed(['bf62e08ac11c.koreacentral.horizondb.azure.com'])
param zoneName string
param vnetId string
@description('Exact read/write address independently verified on the approved endpoint NIC.')
param writerAddress string

resource zone 'Microsoft.Network/privateDnsZones@2024-06-01' = {
  name: zoneName
  location: 'global'
}
resource writer 'Microsoft.Network/privateDnsZones/A@2024-06-01' = {
  parent: zone
  name: 'rw'
  properties: {
    ttl: 30
    aRecords: [{ ipv4Address: writerAddress }]
  }
}
resource link 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2024-06-01' = {
  parent: zone
  name: 'caldova-horizon'
  location: 'global'
  properties: {
    registrationEnabled: false
    virtualNetwork: { id: vnetId }
  }
}
