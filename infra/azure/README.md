# infra/azure: the Azure resources around the Fabric workspace

`main.bicep` declares everything in one resource group, `rg-intus` (UK South):

| Resource | Why |
|---|---|
| Storage account, ADLS Gen2 (hierarchical namespace), container `landing` | The raw extract lands here; the lakehouse reads it through a OneLake shortcut |
| Log Analytics workspace `log-intus`, 0.1 GB/day cap | Storage read/write/delete logs, via a diagnostic setting |
| Role assignments | The loading user may write the lake; the Fabric workspace identity may only read it |

Sign-in is Microsoft Entra ID everywhere: the storage account refuses account keys and SAS
tokens, so no secret exists to store (no Key Vault, D-042).

## Deploy

```bash
make fabric-azure          # = intus-fabric azure-deploy
intus-fabric azure-deploy --what-if   # preview only
```

The command makes sure the Fabric workspace has its identity, registers the resource
providers, creates the resource group, compiles the Bicep (`az bicep build`), prints the
what-if, deploys, and creates the Fabric connection `intus-adls-landing` from the outputs.
The signed-in user's object id and the workspace identity's object id are passed as
parameters: nothing identifying is written in the repository.

The same template with the Azure CLI alone (after `az login`):

```bash
az group create -n rg-intus -l uksouth
az deployment group what-if -g rg-intus -f infra/azure/main.bicep \
  -p adminObjectId=<your object id> workspaceIdentityObjectId=<workspace identity>
az deployment group create -g rg-intus -n intus-ring -f infra/azure/main.bicep -p ...
```

## Remove

`az group delete -n rg-intus` removes every resource; the Fabric connection is deleted
separately (Fabric portal, Settings, Manage connections and gateways).
