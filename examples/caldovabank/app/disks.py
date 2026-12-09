"""Resolve only Azure's persistent LUN0 link, never a guessed Linux disk name."""
import json
import subprocess
from pathlib import Path

from app.environment import current


def data_disk(controller=None):
    device = Path("/dev/disk/azure/data/by-lun/0" if (controller or current().disk_controller) == "NVMe"
                  else "/dev/disk/azure/scsi1/lun0")
    if not device.is_block_device():
        raise RuntimeError("Persistent Azure LUN0 is missing; verify azure-vm-utils and disk attachment")
    disks = json.loads(subprocess.check_output(
        ["lsblk", "--json", "--paths", "--output", "NAME,TYPE,MOUNTPOINTS", str(device)],
        text=True, timeout=15,
    ))["blockdevices"]
    if (len(disks) != 1 or disks[0].get("type") != "disk"
            or Path(disks[0]["name"]).resolve() != device.resolve()
            or disks[0].get("children")
            or any(mount not in (None, "/pgdata") for mount in disks[0]["mountpoints"])):
        raise RuntimeError("Azure LUN0 must be an unpartitioned data disk, not OS/temp or another mount")
    return str(device)


def verify_mount(device):
    source = subprocess.check_output(
        ["findmnt", "-n", "-o", "SOURCE", "--mountpoint", "/pgdata"], text=True, timeout=15,
    ).strip()
    if not source or Path(source).resolve() != Path(device).resolve():
        raise RuntimeError("/pgdata is not mounted from the approved persistent LUN0")
