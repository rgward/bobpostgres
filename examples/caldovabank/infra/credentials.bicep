resource vault 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: 'cdb-dcsdempcnmyig'
  scope: resourceGroup('0efc44aa-c965-420f-aac4-fff305dbcc97', 'caldovabank-rg')
}
output vaultName string = vault.name
output vaultId string = vault.id
