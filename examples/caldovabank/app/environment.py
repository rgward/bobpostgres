"""Explicit deployment scopes; selecting a region never redirects an existing environment."""
import os
from dataclasses import dataclass


@dataclass(frozen=True)
class Environment:
    region: str
    resource_group: str
    cluster: str
    vault_name: str
    storage_name: str
    subscription: str = "0efc44aa-c965-420f-aac4-fff305dbcc97"
    zones: tuple[str, str, str] = ("1", "2", "3")
    horizon_public_host: str | None = None
    horizon_private_link: bool = False
    scale: int = 16000
    database_sku: str = "Standard_E8ds_v5"
    worker_sku: str = "Standard_D8ds_v5"
    worker_memory_gib: int = 32
    disk_controller: str = "SCSI"
    database_name: str = "caldova_bank"
    horizon_pool: str = "DefaultPool"

    @property
    def horizon_route(self):
        if self.horizon_private_link:
            return "private-link"
        return "azure-services" if self.horizon_public_host else "private"

    @property
    def resource_prefix(self):
        return f"/subscriptions/{self.subscription}/resourceGroups/{self.resource_group}"

    @property
    def vault_url(self):
        return f"https://{self.vault_name}.vault.azure.net"

    @property
    def blob_url(self):
        return f"https://{self.storage_name}.blob.core.windows.net"

    def check_resource(self, resource_id):
        if not resource_id.lower().startswith((self.resource_prefix + "/providers/").lower()):
            raise RuntimeError("Resource is outside the selected banking environment")


ENVIRONMENTS = {
    "orcas-pmteam": Environment(
        "koreacentral", "caldovabank-krc-orcas-pl-rg", "caldova-bank-krc-orcas-pl",
        "cdb-orcas-pmteam", "cdborcaspmteam",
        subscription="5c5037e5-d3f1-4e7b-b3a9-f6bf94902b30", zones=("3", "2", "1"),
        scale=13333, database_sku="Standard_E8s_v6", worker_sku="Standard_E8s_v6",
        worker_memory_gib=64, disk_controller="NVMe", database_name="caldova_bare",
        horizon_pool="benchmark",
        horizon_public_host="rw.e29a367db587.koreacentral.horizondb.azure.com",
        horizon_private_link=True,
    ),
    "centralus": Environment("centralus", "caldovabank-rg", "caldova-bank-database",
                             "cdb-dcsdempcnmyig", "cdbdcsdempcnmyig"),
    "japaneast": Environment("japaneast", "caldovabank-jpe-rg", "caldova-bank-jpe",
                            "cdb-jpe2-bobward", "cdbjpebobward", zones=("3", "1", "2"),
                            horizon_public_host="rw.e713ef825b69.japaneast.horizondb.azure.com"),
    "koreacentral": Environment("koreacentral", "caldovabank-krc-rg", "caldova-bank-krc",
                               "cdb-krc2-bobward", "cdbkrcbobward",
                               scale=13333, database_sku="Standard_E8s_v6",
                               worker_sku="Standard_E8s_v6", worker_memory_gib=64,
                               disk_controller="NVMe",
                               horizon_public_host="rw.bf62e08ac11c.koreacentral.horizondb.azure.com",
                               horizon_private_link=True),
    "australiaeast": Environment("australiaeast", "caldovabank-aue-rg", "caldova-bank-aue",
                                "cdb-aue-bobward", "cdbauebobward"),
}


def current():
    name = os.environ.get("BANK_ENVIRONMENT", "centralus")
    if name not in ENVIRONMENTS:
        raise ValueError("Unknown banking environment; expected " + ", ".join(ENVIRONMENTS))
    return ENVIRONMENTS[name]
