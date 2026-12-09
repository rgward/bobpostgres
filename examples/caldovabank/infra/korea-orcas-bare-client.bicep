param sshPublicKey string

var contactTags = { Contact: 'Bob Ward', demo: 'caldovabank', purpose: 'bare-private-pgbench' }
var worker = '/opt/caldova-bare/client.py'
var cloudInit = '#cloud-config\nwrite_files:\n  - path: ${worker}\n    permissions: \'0700\'\n    encoding: b64\n    content: ${base64(loadTextContent('../tools/bare_pgbench_client.py'))}\n  - path: /opt/caldova-bare/app/native_packages.py\n    permissions: \'0600\'\n    encoding: b64\n    content: ${base64(loadTextContent('../app/native_packages.py'))}\nruncmd:\n  - [python3, ${worker}, prepare]\n'

resource vnet 'Microsoft.Network/virtualNetworks@2024-05-01' existing = {
  name: 'caldova-proof-vnet'
}
resource subnet 'Microsoft.Network/virtualNetworks/subnets@2024-05-01' = {
  parent: vnet
  name: 'bare-client'
  properties: {
    addressPrefix: '10.74.3.0/24'
    networkSecurityGroup: { id: resourceId('Microsoft.Network/networkSecurityGroups', 'caldova-proof-client-nsg') }
    natGateway: { id: resourceId('Microsoft.Network/natGateways', 'caldova-proof-egress') }
  }
}
resource nic 'Microsoft.Network/networkInterfaces@2024-05-01' = {
  name: 'caldova-bare-pgbench-nic'
  location: 'koreacentral'
  tags: contactTags
  properties: {
    ipConfigurations: [{
      name: 'private'
      properties: {
        privateIPAllocationMethod: 'Static'
        privateIPAddress: '10.74.3.4'
        subnet: { id: subnet.id }
      }
    }]
  }
}
resource vm 'Microsoft.Compute/virtualMachines@2024-11-01' = {
  name: 'caldova-bare-pgbench'
  location: 'koreacentral'
  zones: ['3']
  tags: contactTags
  properties: {
    hardwareProfile: { vmSize: 'Standard_E8s_v6' }
    osProfile: {
      computerName: 'caldova-bare-pgbench'
      adminUsername: 'azureoperator'
      customData: base64(cloudInit)
      linuxConfiguration: {
        disablePasswordAuthentication: true
        ssh: { publicKeys: [{ path: '/home/azureoperator/.ssh/authorized_keys', keyData: sshPublicKey }] }
      }
    }
    storageProfile: {
      diskControllerType: 'NVMe'
      imageReference: { publisher: 'Canonical', offer: 'ubuntu-24_04-lts', sku: 'server', version: 'latest' }
      osDisk: { createOption: 'FromImage', diskSizeGB: 64, managedDisk: { storageAccountType: 'Premium_LRS' } }
    }
    networkProfile: { networkInterfaces: [{ id: nic.id }] }
  }
}
