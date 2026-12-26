"""Assemble frozen links without loading any project modules."""
import json
import os
from pathlib import Path
import re
import shutil
import sys

out = Path(os.environ["out"])
out.mkdir()
modules = out
if sys.argv[1] == "entry":
    shutil.copyfile(os.environ["plan"], out / ".clot-plan.json")
elif sys.argv[1] == "zone":
    shutil.copyfile(os.environ["manifest"], out / "package.json")
    shutil.copyfile(os.environ["source"], out / "index.js")
    modules = out / "node_modules"
else:
    raise ValueError("unknown output role")
for link in json.loads(os.environ["links"]):
    name, target = link["name"], Path(link["path"])
    if not re.fullmatch(r"(@zone/)?[a-z][a-z0-9-]{0,48}", name) or target.parent != Path("/nix/store"):
        raise ValueError("invalid binding")
    path = modules / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(target)
