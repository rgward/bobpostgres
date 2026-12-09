"""Cross-build ready-to-deploy Linux/Python3.12 App Service zip from any OS."""
import hashlib
import json
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
STAGE = DIST / "app"
shutil.rmtree(STAGE, ignore_errors=True)
STAGE.mkdir(parents=True)
for name in ("app", "workloads"):
    shutil.copytree(ROOT / name, STAGE / name, ignore=shutil.ignore_patterns("__pycache__"))
shutil.copy(ROOT / "requirements.txt", STAGE)
subprocess.run([
    sys.executable, "-m", "pip", "install", "--requirement", str(ROOT / "requirements.txt"),
    "--target", str(STAGE / ".python_packages/lib/site-packages"),
    "--platform", "manylinux2014_x86_64", "--python-version", "3.12",
    "--implementation", "cp", "--abi", "cp312", "--only-binary=:all:",
], check=True, timeout=900)


def archive(path, include_dependencies):
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zipped:
        for file in sorted(STAGE.rglob("*")):
            relative = file.relative_to(STAGE)
            if file.is_file() and "__pycache__" not in file.parts:
                if include_dependencies or relative.parts[0] != ".python_packages":
                    zipped.write(file, relative.as_posix())


archive(DIST / "app.zip", True)
archive(DIST / "workers.zip", False)
metadata = {
    name: hashlib.sha256((DIST / name).read_bytes()).hexdigest()
    for name in ("app.zip", "workers.zip")
}
metadata["sourceFiles"] = {
    file.relative_to(ROOT).as_posix(): hashlib.sha256(file.read_bytes()).hexdigest()
    for folder in ("app", "workloads", "infra", "scripts", "tools")
    for file in sorted((ROOT / folder).rglob("*"))
    if file.is_file() and "__pycache__" not in file.parts and not file.name.endswith(".local.json")
}
metadata["sourceFiles"]["requirements.txt"] = hashlib.sha256((ROOT / "requirements.txt").read_bytes()).hexdigest()
(DIST / "build.json").write_text(json.dumps(metadata, indent=2))
print("Built Linux cp312 dist/app.zip, dist/workers.zip and SHA256 dist/build.json")
