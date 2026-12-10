# infra/azure: the Azure resources around the Fabric workspace

`main.bicep` declares everything in one resource group, `rg-intus` (UK South):

| Resource | Why |
|---|---|
| Storage account, ADLS Gen2 (hierarchical namespace), container `landing` | The raw extract lands here; the lakehouse reads it through a OneLake shortcut |
| Azure SQL server (Entra-only sign-in, system-assigned identity) + database `sqldb-intus-crm` on the free offer | The CRM system of record; Fabric mirrors it into OneLake |
| Firewall rules | "Allow Azure services" (Fabric reaches the server) and the loading machine's IP (`INTUS_AZURE_CLIENT_IP` in `.env`) |
| Log Analytics workspace `log-intus`, 0.1 GB/day cap | Storage read/write/delete logs and SQL errors, timeouts, deadlocks, via diagnostic settings |
| Role assignments | The loading user may write the lake; the Fabric workspace identity may only read it |

Sign-in is Microsoft Entra ID everywhere: the storage account refuses account keys and SAS
tokens, and the SQL server refuses SQL logins, so no secret exists to store (no Key Vault,
D-042).

The free database gives 100,000 vCore-seconds and 32 GB a month. When the allowance runs
out it pauses until the next month instead of billing (`freeLimitExhaustionBehavior:
AutoPause`). Awake, it used about 2,200 vCore-seconds an hour here, so the allowance is
roughly 45 awake hours. Whether a running mirror stops it pausing was not tested; stop
mirroring at the end of a session (`intus-fabric mirror-stop`) so it cannot.

## Deploy

```bash
make fabric-azure          # = intus-fabric azure-deploy
intus-fabric azure-deploy --what-if   # preview only
```

The command makes sure the Fabric workspace has its identity, registers the resource
providers, creates the resource group, compiles the Bicep (`az bicep build`), prints the
what-if, deploys, creates the Fabric connections `intus-adls-landing` and `intus-crm-sql`
from the outputs, and adds the SQL server's identity to the workspace (mirroring writes
through it, D-043).
The signed-in user's object id and the workspace identity's object id are passed as
parameters: nothing identifying is written in the repository.

The same template with the Azure CLI alone (after `az login`):

```bash
az group create -n rg-intus -l uksouth
az deployment group what-if -g rg-intus -f infra/azure/main.bicep \
  -p adminObjectId=<your object id> adminLogin=<your sign-in name> \
     workspaceIdentityObjectId=<workspace identity> clientIp=<your public IP>
az deployment group create -g rg-intus -n intus-ring -f infra/azure/main.bicep -p ...
```

## Remove

Stop the mirror first (Fabric portal, `mi_intus_crm`, Stop replication). Then
`az group delete -n rg-intus` removes every resource; the Fabric connections are deleted
separately (Fabric portal, Settings, Manage connections and gateways).
