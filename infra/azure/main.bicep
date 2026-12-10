// The Azure resources around the Fabric workspace ("the Azure ring").
//
// Deployed into one resource group by `intus-fabric azure-deploy` (or
// `az deployment group create`, see infra/azure/README.md). Everything is
// sign-in by Microsoft Entra ID: the storage account refuses shared keys, the
// SQL server refuses SQL logins, so there is no secret to store anywhere and
// hence no Key Vault (docs/DECISIONS.md D-042).
//
//   storage   ADLS Gen2 account; container `landing` holds the raw extract,
//             which the lakehouse reads through a OneLake shortcut
//   sql       Azure SQL logical server + one database on the free offer: the
//             CRM system of record, mirrored into Fabric (D-043)
//   logs      Log Analytics workspace with a daily cap; storage and SQL send
//             their diagnostic logs there
//
// Identity and network inputs are parameters, never literals: the repository
// is public and carries no tenant, object id or IP address.

targetScope = 'resourceGroup'

@description('Azure region for every resource.')
param location string = resourceGroup().location

@description('Short name used in every resource name.')
param prefix string = 'intus'

@description('Object id of the Entra user who loads the data and administers the SQL server.')
param adminObjectId string

@description('Sign-in name (UPN) of that user, shown as the SQL server\'s Entra admin.')
param adminLogin string

@description('Service principal object id of the Fabric workspace identity.')
param workspaceIdentityObjectId string

@description('Public IPv4 address allowed through the SQL firewall (the loading machine). Empty: none.')
param clientIp string = ''

@description('Log Analytics daily ingestion cap in GB; ingestion stops for the day when reached.')
param logDailyCapGb string = '0.1'

// Storage and SQL server names are global DNS names, so they carry a suffix
// that is stable for this resource group but unique across Azure.
var suffix = take(uniqueString(resourceGroup().id), 6)
var storageName = '${prefix}lake${suffix}'
var sqlServerName = 'sql-${prefix}-${suffix}'
var crmDatabaseName = 'sqldb-${prefix}-crm'

// Built-in role definition ids (the same in every tenant).
var storageBlobDataContributor = 'ba92f5b4-2d11-453d-a403-e96b0029c9fe'
var storageBlobDataReader = '2a2b9908-6ea1-4ae2-8e65-a410df84e7d1'

// ------------------------------------------------------------------ logs

resource logs 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: 'log-${prefix}'
  location: location
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: 30
    workspaceCapping: { dailyQuotaGb: json(logDailyCapGb) }
  }
}

// --------------------------------------------------------------- storage

resource lake 'Microsoft.Storage/storageAccounts@2023-05-01' = {
  name: storageName
  location: location
  kind: 'StorageV2'
  sku: { name: 'Standard_LRS' }
  properties: {
    isHnsEnabled: true // hierarchical namespace = ADLS Gen2
    accessTier: 'Hot'
    minimumTlsVersion: 'TLS1_2'
    supportsHttpsTrafficOnly: true
    allowBlobPublicAccess: false
    allowSharedKeyAccess: false // Entra ID only: no account keys, no SAS
    defaultToOAuthAuthentication: true
    publicNetworkAccess: 'Enabled'
  }
}

resource blobs 'Microsoft.Storage/storageAccounts/blobServices@2023-05-01' = {
  parent: lake
  name: 'default'
}

resource landing 'Microsoft.Storage/storageAccounts/blobServices/containers@2023-05-01' = {
  parent: blobs
  name: 'landing'
  properties: { publicAccess: 'None' }
}

// The loader writes the extract; the workspace identity only reads it.
resource adminWritesLake 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: lake
  name: guid(lake.id, adminObjectId, storageBlobDataContributor)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', storageBlobDataContributor)
    principalId: adminObjectId
    principalType: 'User'
  }
}

resource workspaceReadsLake 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  scope: lake
  name: guid(lake.id, workspaceIdentityObjectId, storageBlobDataReader)
  properties: {
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', storageBlobDataReader)
    principalId: workspaceIdentityObjectId
    principalType: 'ServicePrincipal'
  }
}

resource lakeDiagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  scope: blobs
  name: 'to-log-analytics'
  properties: {
    workspaceId: logs.id
    logs: [
      { category: 'StorageRead', enabled: true }
      { category: 'StorageWrite', enabled: true }
      { category: 'StorageDelete', enabled: true }
    ]
  }
}

// ------------------------------------------------------------------- sql

resource sqlServer 'Microsoft.Sql/servers@2023-08-01' = {
  name: sqlServerName
  location: location
  // A system-assigned identity is what Fabric mirroring uses to publish the
  // change feed into OneLake.
  identity: { type: 'SystemAssigned' }
  properties: {
    minimalTlsVersion: '1.2'
    publicNetworkAccess: 'Enabled'
    administrators: {
      administratorType: 'ActiveDirectory'
      azureADOnlyAuthentication: true // no SQL logins, no passwords
      login: adminLogin
      sid: adminObjectId
      tenantId: subscription().tenantId
      principalType: 'User'
    }
  }
}

// Fabric reaches the server from Azure's own address space; this rule (the
// 0.0.0.0 pair) is Azure SQL's "allow Azure services" switch.
resource allowAzure 'Microsoft.Sql/servers/firewallRules@2023-08-01' = {
  parent: sqlServer
  name: 'AllowAllWindowsAzureIps'
  properties: { startIpAddress: '0.0.0.0', endIpAddress: '0.0.0.0' }
}

resource allowClient 'Microsoft.Sql/servers/firewallRules@2023-08-01' = if (!empty(clientIp)) {
  parent: sqlServer
  name: 'loader'
  properties: { startIpAddress: clientIp, endIpAddress: clientIp }
}

// The free offer: serverless General Purpose, 100,000 vCore-seconds and
// 32 GB a month at no charge. When the allowance runs out the database
// pauses until the next month instead of billing.
resource crm 'Microsoft.Sql/servers/databases@2023-08-01' = {
  parent: sqlServer
  name: crmDatabaseName
  location: location
  sku: { name: 'GP_S_Gen5', tier: 'GeneralPurpose', family: 'Gen5', capacity: 2 }
  properties: {
    useFreeLimit: true
    freeLimitExhaustionBehavior: 'AutoPause'
    autoPauseDelay: 60
    minCapacity: json('0.5')
    maxSizeBytes: 34359738368
    zoneRedundant: false
    requestedBackupStorageRedundancy: 'Local'
  }
}

resource crmDiagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  scope: crm
  name: 'to-log-analytics'
  properties: {
    workspaceId: logs.id
    logs: [
      { category: 'Errors', enabled: true }
      { category: 'Timeouts', enabled: true }
      { category: 'Deadlocks', enabled: true }
    ]
  }
}

// ---------------------------------------------------------------- outputs

output storageAccount string = lake.name
output dfsEndpoint string = lake.properties.primaryEndpoints.dfs
output landingContainer string = landing.name
output sqlServerFqdn string = sqlServer.properties.fullyQualifiedDomainName
output crmDatabase string = crm.name
output sqlServerPrincipalId string = sqlServer.identity.principalId
output logAnalyticsWorkspace string = logs.name
