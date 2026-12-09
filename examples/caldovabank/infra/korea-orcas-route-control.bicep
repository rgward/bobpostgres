param enablePublic bool
param clusterTags object
param clusterProperties object

resource rule 'Microsoft.HorizonDb/clusters/pools/firewallRules@2026-10-01-preview' = if (enablePublic) {
  name: 'caldova-bank-krc-orcas-pl/benchmark/CaldovaRouteComparisonEgress'
  properties: {
    description: 'Temporary approved route diagnostic; dedicated NAT IPv4 only'
    startIpAddress: '52.141.1.16'
    endIpAddress: '52.141.1.16'
  }
}
resource cluster 'Microsoft.HorizonDb/clusters@2026-10-01-preview' = {
  name: 'caldova-bank-krc-orcas-pl'
  location: 'koreacentral'
  tags: clusterTags
  properties: union(clusterProperties, {
    network: union(clusterProperties.network, { publicAccess: enablePublic ? 'Enabled' : 'Disabled' })
  })
  dependsOn: [rule]
}
