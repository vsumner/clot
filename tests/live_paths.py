"""Compare only Clot's six measured closures to the live normal daemon, offline."""

import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "docs/daemon.json"


def check(home):
    env = dict(HOME=str(home), PATH=os.environ["PATH"], NIX_USER_CONF_FILES="/dev/null", NIX_REMOTE="daemon",
               NIX_CONFIG="experimental-features = nix-command\nallow-import-from-derivation = false\n"
                          "substituters =\nbuilders =\naccept-flake-config = false\n")

    def nix(*args):
        result = subprocess.run(["nix", "--offline", *args], env=env, cwd=home, text=True,
                                capture_output=True, timeout=120)
        if result.returncode:
            raise SystemExit(result.stderr[-700:] + "\nCheck that the measured Clot outputs and recipes are still present.")
        return result.stdout

    data = json.loads(BASELINE.read_bytes())
    info = json.loads(nix("store", "info", "--json"))
    if info["url"] != "daemon" or info["version"] != data["daemon"]["version"]:
        raise SystemExit("Expected the same local Nix daemon version as docs/daemon.json")
    cases = data["cases"]
    assert set(cases) == {f"{n}-{fmt}" for n in (17, 128) for fmt in ("npm", "pnpm", "bun")}
    verified = {}
    for key, case in cases.items():
        size, fmt = key.split("-")
        root = case["root"]
        assert re.fullmatch(r"/nix/store/[0-9a-z]{32}-clot-" + fmt + "-tree", root)
        observed = json.loads(nix("path-info", "--recursive", "--json", "--json-format", "1", root))
        assert set(observed) == set(case["hashes"]) == set(case["derivations"]) and len(observed) == int(size) + 1
        for path, item in observed.items():
            assert re.fullmatch(r"/nix/store/[0-9a-z]{32}-clot-[a-z0-9.-]+", path)
            assert item["narHash"] == case["hashes"][path] and item["deriver"] == case["derivations"][path]
            assert re.fullmatch(r"/nix/store/[0-9a-z]{32}-clot-[a-z0-9.-]+\.drv", item["deriver"])
            assert verified.setdefault(path, item["deriver"]) == item["deriver"]
        print(f"Matched {key} · {len(observed)} outputs · {Path(root).name}", flush=True)
    assert len(verified) == len(set(verified.values())) == 134
    recipes = json.loads(nix("derivation", "show", *sorted(verified.values())))
    by_output = {v["env"]["out"]: "/nix/store/" + Path(k).name
                 for k, v in recipes.get("derivations", recipes).items()}
    assert by_output == verified
    # Use the default Nix trust and full content checks on these exact paths only.
    nix("store", "verify", *sorted(verified))
    print("Verified 134 distinct live outputs, NAR hashes and derivations against", data["revision"][:7])


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("run without -O")
    with tempfile.TemporaryDirectory(prefix="verify-live-", dir=ROOT) as temp:
        check(Path(temp))
