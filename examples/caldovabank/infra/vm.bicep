param name string
param location string
@allowed(['1', '2', '3'])
param zone string = '1'
param identityId string
param subnetId string
param ipAddress string
param size string
@allowed(['SCSI', 'NVMe'])
param diskControllerType string = 'SCSI'
param sshPublicKey string
param adminUsername string = 'azureoperator'
param config object
param dataDiskGiB int
param dataDiskIops int
param dataDiskMBps int

resource nic 'Microsoft.Network/networkInterfaces@2024-05-01' = {
  name: 'caldova-${name}-nic'
  location: location
  properties: { ipConfigurations: [{ name: 'private', properties: { privateIPAllocationMethod: 'Static', privateIPAddress: ipAddress, subnet: { id: subnetId } } }] }
}
resource disk 'Microsoft.Compute/disks@2024-03-02' = if (name == 'database') {
  name: 'caldova-pgdata'
  location: location
  zones: [zone]
  sku: { name: 'PremiumV2_LRS' }
  properties: { creationData: { createOption: 'Empty' }, diskSizeGB: dataDiskGiB, diskIOPSReadWrite: dataDiskIops, diskMBpsReadWrite: dataDiskMBps }
}
var loader = replace(loadTextContent('loader.py'), '__CONFIG64__', base64(string(config)))
var cloudInit = replace(loadTextContent('cloud-init.yml'), '__LOADER__', base64(loader))
resource vm 'Microsoft.Compute/virtualMachines@2024-11-01' = {
  name: 'caldova-${name}'
  location: location
  zones: [zone]
  identity: { type: 'UserAssigned', userAssignedIdentities: { '${identityId}': {} } }
  properties: {
    hardwareProfile: { vmSize: size }
    osProfile: {
      computerName: 'caldova-${name}'
      adminUsername: adminUsername
      customData: base64(cloudInit)
      linuxConfiguration: { disablePasswordAuthentication: true, ssh: { publicKeys: [{ path: '/home/${adminUsername}/.ssh/authorized_keys', keyData: sshPublicKey }] } }
    }
    storageProfile: {
      diskControllerType: diskControllerType
      imageReference: { publisher: 'Canonical', offer: 'ubuntu-24_04-lts', sku: 'server', version: 'latest' }
      osDisk: { createOption: 'FromImage', managedDisk: { storageAccountType: 'Premium_LRS' } }
      dataDisks: name == 'database' ? [{ lun: 0, name: disk!.name, createOption: 'Attach', managedDisk: { id: disk!.id }, caching: 'None' }] : []
    }
    networkProfile: { networkInterfaces: [{ id: nic.id }] }
  }
}
