@secure()
param administratorPassword string
param privateAddress string
param publicAddress string

var vnetId = resourceId('Microsoft.Network/virtualNetworks', 'caldova-proof-vnet')
resource client 'Microsoft.ContainerInstance/containerGroups@2023-05-01' = {
  name: 'caldova-route-latency'
  location: 'koreacentral'
  properties: {
    osType: 'Linux'
    restartPolicy: 'Never'
    subnetIds: [{ id: '${vnetId}/subnets/probe' }]
    dnsConfig: { nameServers: ['168.63.129.16'] }
    containers: [{
      name: 'latency'
      properties: {
        image: 'mcr.microsoft.com/azure-cli@sha256:84d7151b7734d5ad905a066432871e76726e1c8439d831e6c5782feffde2f8be'
        command: ['python3', '-u', '-c', loadTextContent('../tools/route_latency_probe.py')]
        environmentVariables: [
          { name: 'SQL_PROBE_PASSWORD', secureValue: administratorPassword }
          { name: 'SQL_PROBE_REQUIREMENTS', value: loadTextContent('../requirements-private-sql.txt') }
          { name: 'SQL_PROBE_LIBRARY', value: loadTextContent('../tools/private_sql_probe.py') }
          { name: 'ROUTE_PRIVATE_ADDRESS', value: privateAddress }
          { name: 'ROUTE_PUBLIC_ADDRESS', value: publicAddress }
        ]
        resources: { requests: { cpu: 1, memoryInGB: 2 } }
      }
    }]
  }
}
