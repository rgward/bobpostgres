@secure()
param administratorPassword string

resource cluster 'Microsoft.HorizonDb/clusters@2026-10-01-preview' existing = {
  name: 'caldova-bank-krc-orcas-pl'
}
resource authentication 'Microsoft.HorizonDb/clusters/authentications@2026-10-01-preview' = {
  parent: cluster
  name: 'passwordMethod'
  properties: {
    state: 'Enabled'
    administratorLogin: 'caldovaadmin'
    administratorLoginPassword: administratorPassword
  }
}
