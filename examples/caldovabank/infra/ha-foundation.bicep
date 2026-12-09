targetScope = 'resourceGroup'

@description('Reuse the existing primary public SSH key. No public SSH access is created.')
param sshPublicKey string
@allowed(['centralus', 'japaneast', 'koreacentral'])
param location string = 'centralus'
@allowed(['1', '2', '3'])
param standbyZone string = '2'
@allowed(['1', '2', '3'])
param quorumZone string = '3'

var nodes = [
  { name: 'database-standby', zone: standbyZone, ip: '10.42.1.5', size: location == 'koreacentral' ? 'Standard_E8s_v6' : 'Standard_E8ds_v5' }
  { name: 'quorum', zone: quorumZone, ip: '10.42.1.6', size: 'Standard_D2s_v5' }
]
var dbAddresses = ['10.42.1.4', '10.42.1.5']
var quorumAddresses = ['10.42.1.4', '10.42.1.5', '10.42.1.6']
var vnetId = resourceId('Microsoft.Network/virtualNetworks', 'caldova-vnet')

resource dbNsg 'Microsoft.Network/networkSecurityGroups@2024-05-01' existing = {
  name: 'caldova-db-nsg'
}
resource replication 'Microsoft.Network/networkSecurityGroups/securityRules@2024-05-01' = {
  parent: dbNsg
  name: 'ha-postgres'
  properties: {
    priority: 110
    direction: 'Inbound'
    access: 'Allow'
    protocol: 'Tcp'
    sourceAddressPrefixes: dbAddresses
    sourcePortRange: '*'
    destinationAddressPrefixes: dbAddresses
    destinationPortRange: '5432'
  }
}
resource quorum 'Microsoft.Network/networkSecurityGroups/securityRules@2024-05-01' = {
  parent: dbNsg
  name: 'ha-quorum'
  properties: {
    priority: 120
    direction: 'Inbound'
    access: 'Allow'
    protocol: 'Tcp'
    sourceAddressPrefixes: quorumAddresses
    sourcePortRange: '*'
    destinationAddressPrefixes: quorumAddresses
    destinationPortRanges: ['2379', '2380']
  }
}
resource patroni 'Microsoft.Network/networkSecurityGroups/securityRules@2024-05-01' = {
  parent: dbNsg
  name: 'ha-patroni'
  properties: {
    priority: 130
    direction: 'Inbound'
    access: 'Allow'
    protocol: 'Tcp'
    sourceAddressPrefixes: dbAddresses
    sourcePortRange: '*'
    destinationAddressPrefixes: dbAddresses
    destinationPortRange: '8008'
  }
}
resource probe 'Microsoft.Network/networkSecurityGroups/securityRules@2024-05-01' = {
  parent: dbNsg
  name: 'ha-primary-probe'
  properties: {
    priority: 140
    direction: 'Inbound'
    access: 'Allow'
    protocol: 'Tcp'
    sourceAddressPrefix: 'AzureLoadBalancer'
    sourcePortRange: '*'
    destinationAddressPrefixes: dbAddresses
    destinationPortRange: '8008'
  }
}
resource worker 'Microsoft.Network/networkSecurityGroups/securityRules@2024-05-01' = {
  parent: dbNsg
  name: 'ha-worker-postgres'
  properties: {
    priority: 150
    direction: 'Inbound'
    access: 'Allow'
    protocol: 'Tcp'
    sourceAddressPrefix: '10.42.2.4/32'
    sourcePortRange: '*'
    destinationAddressPrefixes: dbAddresses
    destinationPortRange: '5432'
  }
}
resource disk 'Microsoft.Compute/disks@2024-03-02' = {
  name: 'caldova-pgdata-standby'
  location: location
  zones: [standbyZone]
  sku: { name: 'PremiumV2_LRS' }
  properties: {
    creationData: { createOption: 'Empty' }
    diskSizeGB: 1024
    diskIOPSReadWrite: 10000
    diskMBpsReadWrite: 600
  }
}
resource nics 'Microsoft.Network/networkInterfaces@2024-05-01' = [for node in nodes: {
  name: 'caldova-${node.name}-nic'
  location: location
  properties: {
    enableAcceleratedNetworking: true
    ipConfigurations: [{
      name: 'private'
      properties: {
        privateIPAllocationMethod: 'Static'
        privateIPAddress: node.ip
        subnet: { id: '${vnetId}/subnets/database' }
      }
    }]
  }
}]
resource vms 'Microsoft.Compute/virtualMachines@2024-11-01' = [for (node, i) in nodes: {
  name: 'caldova-${node.name}'
  location: location
  zones: [node.zone]
  properties: {
    hardwareProfile: { vmSize: node.size }
    osProfile: {
      computerName: 'caldova-${node.name}'
      adminUsername: 'azureoperator'
      linuxConfiguration: {
        disablePasswordAuthentication: true
        ssh: { publicKeys: [{ path: '/home/azureoperator/.ssh/authorized_keys', keyData: sshPublicKey }] }
      }
    }
    storageProfile: {
      diskControllerType: location == 'koreacentral' && i == 0 ? 'NVMe' : 'SCSI'
      imageReference: { publisher: 'Canonical', offer: 'ubuntu-24_04-lts', sku: 'server', version: 'latest' }
      osDisk: { createOption: 'FromImage', managedDisk: { storageAccountType: 'Premium_LRS' } }
      dataDisks: i == 0 ? [{
        lun: 0
        name: disk.name
        createOption: 'Attach'
        managedDisk: { id: disk.id }
        caching: 'None'
      }] : []
    }
    networkProfile: { networkInterfaces: [{ id: nics[i].id }] }
  }
}]
resource lb 'Microsoft.Network/loadBalancers@2024-05-01' = {
  name: 'caldova-postgres-ha'
  location: location
  sku: { name: 'Standard' }
  properties: {
    frontendIPConfigurations: [{
      name: 'primary'
      zones: ['1', '2', '3']
      properties: {
        privateIPAllocationMethod: 'Static'
        privateIPAddress: '10.42.1.10'
        subnet: { id: '${vnetId}/subnets/database' }
      }
    }]
    backendAddressPools: [{
      name: 'databases'
      properties: {
        loadBalancerBackendAddresses: [for (ip, i) in dbAddresses: {
          name: 'database-${i}'
          properties: { ipAddress: ip, virtualNetwork: { id: vnetId } }
        }]
      }
    }]
    probes: [{
      name: 'patroni-primary'
      properties: { protocol: 'Http', port: 8008, requestPath: '/primary', intervalInSeconds: 5, numberOfProbes: 2 }
    }]
    loadBalancingRules: [{
      name: 'postgres'
      properties: {
        protocol: 'Tcp'
        frontendPort: 5432
        backendPort: 5432
        frontendIPConfiguration: { id: resourceId('Microsoft.Network/loadBalancers/frontendIPConfigurations', 'caldova-postgres-ha', 'primary') }
        backendAddressPool: { id: resourceId('Microsoft.Network/loadBalancers/backendAddressPools', 'caldova-postgres-ha', 'databases') }
        probe: { id: resourceId('Microsoft.Network/loadBalancers/probes', 'caldova-postgres-ha', 'patroni-primary') }
        enableTcpReset: true
        idleTimeoutInMinutes: 30
        disableOutboundSnat: true
      }
    }]
  }
}

output standbyVm string = vms[0].id
output quorumVm string = vms[1].id
output primaryFrontend string = '10.42.1.10'
