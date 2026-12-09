targetScope = 'resourceGroup'
@allowed(['centralus', 'japaneast'])
param location string = 'centralus'
param clusterName string = 'caldova-bank-database'
param standbyName string = '${clusterName}-standby'

// Add only a standby to the existing pool; never replay cluster allocation.
resource cluster 'Microsoft.HorizonDB/clusters@2026-05-01-preview' existing = {
  name: clusterName
}
resource pool 'Microsoft.HorizonDB/clusters/pools@2026-05-01-preview' existing = {
  parent: cluster
  name: 'DefaultPool'
}
resource standby 'Microsoft.HorizonDB/clusters/pools/replicas@2026-05-01-preview' = {
  parent: pool
  name: standbyName
  // Required by the service's add-replica API despite the preview type metadata.
  #disable-next-line BCP037
  location: location
  properties: {
    availabilityZone: '2'
    role: 'Read'
  }
}

output standbyId string = standby.id
