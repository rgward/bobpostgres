@description('Exactly one private writer IP verified from the approved endpoint NIC.')
param writerAddress string

var zoneName = 'e29a367db587.koreacentral.horizondb.azure.com'
var hostName = 'rw.${zoneName}'
var vnetId = resourceId('Microsoft.Network/virtualNetworks', 'caldova-proof-vnet')
var script = loadTextContent('../tools/private_link_probe.py')

resource zone 'Microsoft.Network/privateDnsZones@2020-06-01' = {
  name: zoneName
  location: 'global'
}
resource writer 'Microsoft.Network/privateDnsZones/A@2020-06-01' = {
  parent: zone
  name: 'rw'
  properties: { ttl: 30, aRecords: [{ ipv4Address: writerAddress }] }
}
resource generatedWriter 'Microsoft.Network/privateDnsZones/A@2020-06-01' = {
  parent: zone
  name: 'caldova-bank-krc-orcas-pl.rw'
  properties: { ttl: 30, aRecords: [{ ipv4Address: writerAddress }] }
}
resource link 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2020-06-01' = {
  parent: zone
  name: 'caldova-proof'
  location: 'global'
  properties: { registrationEnabled: false, virtualNetwork: { id: vnetId } }
}
resource client 'Microsoft.ContainerInstance/containerGroups@2023-05-01' = {
  name: 'caldova-private-probe'
  location: 'koreacentral'
  properties: {
    osType: 'Linux'
    restartPolicy: 'Never'
    subnetIds: [{ id: '${vnetId}/subnets/probe' }]
    dnsConfig: { nameServers: ['168.63.129.16'] }
    containers: [{
      name: 'probe'
      properties: {
        image: 'mcr.microsoft.com/azure-cli@sha256:84d7151b7734d5ad905a066432871e76726e1c8439d831e6c5782feffde2f8be'
        command: ['python3', '-u', '-c', script]
        environmentVariables: [
          { name: 'PROBE_HOST', value: hostName }
          { name: 'PROBE_EXPECTED_IP', value: writerAddress }
        ]
        resources: { requests: { cpu: 1, memoryInGB: 2 } }
      }
    }]
  }
  dependsOn: [writer, generatedWriter, link]
}
