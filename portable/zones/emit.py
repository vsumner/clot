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
    main = os.environ.get("main", "index.js")
    if main not in ("app.js", "index.js"):
        raise ValueError("unsupported source entry")
    shutil.copyfile(os.environ["source"], out / main)
    modules = out / "node_modules"
else:
    raise ValueError("unknown output role")
for link in json.loads(os.environ["links"]):
    name, target = link["name"], Path(link["path"])
    if not re.fullmatch(r"(@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*", name) or target.parent != out.parent:
        raise ValueError("invalid binding")
    path = modules / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(target)
    for executable in link.get("bins", []):
        command, filename = executable["name"], executable["path"]
        if (not re.fullmatch(r"[a-z0-9][a-z0-9._-]*", command)
                or any(p in ("", ".", "..") for p in filename.split("/")) or not (target / filename).is_file()):
            raise ValueError("invalid executable")
        (modules / ".bin").mkdir(exist_ok=True)
        (modules / ".bin" / command).symlink_to(f"../{name}/{filename}")
