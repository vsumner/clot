import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from boundary import BLOOD
from reference import ROOT


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(dir=ROOT, prefix="cost-") as tmp, tempfile.TemporaryDirectory(prefix="clot-cost-") as cache:
        folder = Path(tmp)
        shutil.copytree(ROOT / "src/plan", folder / "plan")
        shutil.copytree(ROOT / "pkg/yaml", folder / "yaml")
        shutil.copyfile(ROOT / "tests/graph_cost.blood", folder / "plan/cost_tests.blood")
        (folder / "workspace.blood").write_text('Workspace { toolchain: "0.0.23"\n members: ["plan", "yaml"] }\n')
        env = dict(os.environ, BLOOD_CACHE_DIR=cache, BLOOD_OFFLINE="1", HOME=tmp)
        subprocess.run([BLOOD, "bench", "--samples", "10", "--warmup-ms", "30", "--min-ms", "80", "plan"],
                       cwd=folder, env=env, timeout=90, check=True)
