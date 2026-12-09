param sshPublicKey string

var tags = { Contact: 'Bob Ward', demo: 'caldovabank', purpose: 'bare-private-postgres-ha' }
var nodes = [
  { role: 'primary', zone: '3', ip: '10.74.4.4', size: 'Standard_E8s_v6' }
  { role: 'standby', zone: '2', ip: '10.74.4.5', size: 'Standard_E8s_v6' }
  { role: 'quorum', zone: '1', ip: '10.74.4.6', size: 'Standard_D2s_v5' }
]
var dbAddresses = ['10.74.4.4', '10.74.4.5']
var voters = ['10.74.4.4', '10.74.4.5', '10.74.4.6']
resource vnet 'Microsoft.Network/virtualNetworks@2024-05-01' existing = { name: 'caldova-proof-vnet' }
resource nsg 'Microsoft.Network/networkSecurityGroups@2024-05-01' = {
  name: 'caldova-bare-pg-nsg'
  location: 'koreacentral'
  tags: tags
  properties: {
    securityRules: [
      { name: 'replication', properties: { priority: 100, direction: 'Inbound', access: 'Allow', protocol: 'Tcp', sourceAddressPrefixes: dbAddresses, sourcePortRange: '*', destinationAddressPrefixes: dbAddresses, destinationPortRange: '5432' } }
      { name: 'quorum', properties: { priority: 110, direction: 'Inbound', access: 'Allow', protocol: 'Tcp', sourceAddressPrefixes: voters, sourcePortRange: '*', destinationAddressPrefixes: voters, destinationPortRanges: ['2379', '2380'] } }
      { name: 'patroni', properties: { priority: 120, direction: 'Inbound', access: 'Allow', protocol: 'Tcp', sourceAddressPrefixes: dbAddresses, sourcePortRange: '*', destinationAddressPrefixes: dbAddresses, destinationPortRange: '8008' } }
      { name: 'primary-probe', properties: { priority: 130, direction: 'Inbound', access: 'Allow', protocol: 'Tcp', sourceAddressPrefix: 'AzureLoadBalancer', sourcePortRange: '*', destinationAddressPrefixes: dbAddresses, destinationPortRange: '8008' } }
      { name: 'benchmark-client', properties: { priority: 140, direction: 'Inbound', access: 'Allow', protocol: 'Tcp', sourceAddressPrefix: '10.74.3.4/32', sourcePortRange: '*', destinationAddressPrefixes: dbAddresses, destinationPortRange: '5432' } }
      { name: 'deny-inbound', properties: { priority: 4096, direction: 'Inbound', access: 'Deny', protocol: '*', sourceAddressPrefix: '*', sourcePortRange: '*', destinationAddressPrefix: '*', destinationPortRange: '*' } }
    ]
  }
}
resource subnet 'Microsoft.Network/virtualNetworks/subnets@2024-05-01' = {
  parent: vnet
  name: 'bare-postgres'
  properties: {
    addressPrefix: '10.74.4.0/24'
    networkSecurityGroup: { id: nsg.id }
    natGateway: { id: resourceId('Microsoft.Network/natGateways', 'caldova-proof-egress') }
  }
}
resource disks 'Microsoft.Compute/disks@2024-03-02' = [for node in take(nodes, 2): {
  name: 'caldova-bare-pg-${node.role}-data'
  location: 'koreacentral'
  zones: [node.zone]
  tags: tags
  sku: { name: 'PremiumV2_LRS' }
  properties: {
    creationData: { createOption: 'Empty' }
    diskSizeGB: 1024
    diskIOPSReadWrite: 10000
    diskMBpsReadWrite: 600
  }
}]
resource nics 'Microsoft.Network/networkInterfaces@2024-05-01' = [for node in nodes: {
  name: 'caldova-bare-pg-${node.role}-nic'
  location: 'koreacentral'
  tags: tags
  properties: {
    enableAcceleratedNetworking: true
    ipConfigurations: [{
      name: 'private'
      properties: {
        privateIPAllocationMethod: 'Static'
        privateIPAddress: node.ip
        subnet: { id: subnet.id }
      }
    }]
  }
}]
resource vms 'Microsoft.Compute/virtualMachines@2024-11-01' = [for (node, i) in nodes: {
  name: 'caldova-bare-pg-${node.role}'
  location: 'koreacentral'
  zones: [node.zone]
  tags: tags
  properties: {
    hardwareProfile: { vmSize: node.size }
    osProfile: {
      computerName: 'caldova-bare-pg-${node.role}'
      adminUsername: 'azureoperator'
      linuxConfiguration: {
        disablePasswordAuthentication: true
        ssh: { publicKeys: [{ path: '/home/azureoperator/.ssh/authorized_keys', keyData: sshPublicKey }] }
      }
    }
    storageProfile: {
      diskControllerType: i < 2 ? 'NVMe' : 'SCSI'
      imageReference: { publisher: 'Canonical', offer: 'ubuntu-24_04-lts', sku: 'server', version: 'latest' }
      osDisk: { createOption: 'FromImage', diskSizeGB: 64, managedDisk: { storageAccountType: 'Premium_LRS' } }
      dataDisks: i < 2 ? [{
        lun: 0
        name: 'caldova-bare-pg-${node.role}-data'
        createOption: 'Attach'
        managedDisk: { id: resourceId('Microsoft.Compute/disks', 'caldova-bare-pg-${node.role}-data') }
        caching: 'None'
      }] : []
    }
    networkProfile: { networkInterfaces: [{ id: nics[i].id }] }
  }
  dependsOn: [disks]
}]
resource lb 'Microsoft.Network/loadBalancers@2024-05-01' = {
  name: 'caldova-bare-pg-lb'
  location: 'koreacentral'
  tags: tags
  sku: { name: 'Standard' }
  properties: {
    frontendIPConfigurations: [{
      name: 'primary'
      zones: ['1', '2', '3']
      properties: { privateIPAllocationMethod: 'Static', privateIPAddress: '10.74.4.10', subnet: { id: subnet.id } }
    }]
    backendAddressPools: [{
      name: 'databases'
      properties: {
        loadBalancerBackendAddresses: [
          { name: 'database-0', properties: { ipAddress: dbAddresses[0], virtualNetwork: { id: vnet.id } } }
          { name: 'database-1', properties: { ipAddress: dbAddresses[1], virtualNetwork: { id: vnet.id } } }
        ]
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
        frontendIPConfiguration: { id: resourceId('Microsoft.Network/loadBalancers/frontendIPConfigurations', 'caldova-bare-pg-lb', 'primary') }
        backendAddressPool: { id: resourceId('Microsoft.Network/loadBalancers/backendAddressPools', 'caldova-bare-pg-lb', 'databases') }
        probe: { id: resourceId('Microsoft.Network/loadBalancers/probes', 'caldova-bare-pg-lb', 'patroni-primary') }
        enableTcpReset: true
        idleTimeoutInMinutes: 30
        disableOutboundSnat: true
      }
    }]
  }
}
resource zone 'Microsoft.Network/privateDnsZones@2024-06-01' = {
  name: 'caldova.internal'
  location: 'global'
  tags: tags
}
resource dnsLink 'Microsoft.Network/privateDnsZones/virtualNetworkLinks@2024-06-01' = {
  parent: zone
  name: 'bare-postgres'
  location: 'global'
  tags: tags
  properties: { registrationEnabled: false, virtualNetwork: { id: vnet.id } }
}
resource writer 'Microsoft.Network/privateDnsZones/A@2024-06-01' = {
  parent: zone
  name: 'database'
  properties: { ttl: 30, aRecords: [{ ipv4Address: '10.74.4.10' }], metadata: { Contact: 'Bob Ward' } }
}
