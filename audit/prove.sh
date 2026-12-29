#!/bin/sh
# Local security-audit repros for Clot. Does not contact external registries.
# Requires: Python 3, tar, and optionally Blood 0.0.23 on PATH to rebuild the CLI.
set -eu
ROOT=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)
WORKDIR=${TMPDIR:-/tmp}/clot-audit-prove
rm -rf "$WORKDIR"
mkdir -p "$WORKDIR"
BLOOD=${BLOOD:-blood}

need() {
    command -v "$1" >/dev/null 2>&1 || {
        echo "missing tool: $1" >&2
        exit 1
    }
}

need python3
need tar
need timeout

echo "== finding 1: unbounded planner/CLI reads =="
if ! command -v "$BLOOD" >/dev/null 2>&1; then
    echo "Blood is required to rebuild clot/clotverify for finding 1" >&2
    exit 1
fi

SRC=$WORKDIR/src
mkdir -p "$SRC/pkg" "$SRC/src"
# yaml/verify come from the Blood 0.0.23 source tree if BLOOD_SRC is set.
if [ -z "${BLOOD_SRC:-}" ]; then
    echo "set BLOOD_SRC to an extracted blood-0.0.23 source tree" >&2
    exit 1
fi
cp -R "$BLOOD_SRC/pkg/yaml" "$SRC/pkg/yaml"
cp -R "$BLOOD_SRC/pkg/verify" "$SRC/pkg/verify"
cp -R "$ROOT/src/plan" "$SRC/src/plan"
cp -R "$ROOT/src/verify" "$SRC/src/verify"
cp -R "$ROOT/src/cli" "$SRC/src/cli"
cat > "$SRC/workspace.blood" <<'EOF'
Workspace {
    toolchain: "0.0.23"
    members: ["src/*", "pkg/*"]
}
EOF
(
    cd "$SRC"
    export BLOOD_OFFLINE=1
    export BLOOD_CACHE_DIR="$WORKDIR/blood-cache"
    "$BLOOD" load --stage-only . >/dev/null
    "$BLOOD" build --release clotverify.main -o "$WORKDIR/clot-verify" >/dev/null
    "$BLOOD" build --release clot.main -o "$WORKDIR/clot" >/dev/null
)

PROJ=$WORKDIR/proj
mkdir -p "$PROJ"
cp "$ROOT/fixtures/base/package.json" "$PROJ/"
ln -s /dev/urandom "$PROJ/package-lock.json"
MIRROR=$WORKDIR/mirror
mkdir -p "$MIRROR"

echo "-- clot plan with package-lock.json -> /dev/urandom (expect hang/OOM, timeout 124) --"
set +e
timeout 2 "$WORKDIR/clot" plan npm "$PROJ/package.json" "$PROJ/package-lock.json" "$ROOT/policy.json"
echo "plan_exit:$?"
set -e

echo "-- RSS growth while planning /dev/urandom --"
python3 - "$WORKDIR/clot-verify" "$ROOT" <<'PY'
import subprocess, sys, time, signal
verify, root = sys.argv[1], sys.argv[2]
cmd = [verify, "plan", "npm", f"{root}/fixtures/base/package.json", "/dev/urandom", f"{root}/policy.json"]
p = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
samples = []
for i in range(6):
    time.sleep(0.25)
    with open(f"/proc/{p.pid}/status") as f:
        rss = int([line for line in f if line.startswith("VmRSS:")][0].split()[1])
    samples.append(rss)
    print(f"t={0.25*(i+1):.2f}s rss_kb={rss}")
p.send_signal(signal.SIGKILL)
p.wait()
print("rss_growth_kb", samples[-1] - samples[0])
if samples[-1] - samples[0] < 100000:
    raise SystemExit("expected unbounded RSS growth")
PY

echo "-- locked install hangs on the same symlink --"
set +e
timeout 2 "$WORKDIR/clot" install npm "$PROJ" "$MIRROR" "$ROOT/policy.json" --locked
echo "locked_install_exit:$?"
timeout 2 "$WORKDIR/clot" lock npm "$PROJ" "$MIRROR" "$ROOT/policy.json"
echo "lock_exit:$?"
set -e

echo "-- unlocked install rejects the symlink before reading --"
set +e
timeout 2 "$WORKDIR/clot" install npm "$PROJ" "$MIRROR" "$ROOT/policy.json"
echo "unlocked_install_exit:$?"
set -e

echo "-- portable reader rejects /dev/urandom --"
python3 - <<'PY'
import os, stat
from pathlib import Path

def portable_read(path, limit=1048576):
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, "rb") as f:
        st = os.fstat(fd)
        if not (stat.S_ISREG(st.st_mode) and 0 < st.st_size <= limit):
            raise ValueError(f"expected bounded regular {Path(path).name}")
        return f.read(limit + 1)

try:
    portable_read("/dev/urandom")
    raise SystemExit("portable read accepted /dev/urandom")
except ValueError as e:
    print("portable_read rejected:", e)
PY

echo
echo "== finding 2: original Nix unpack has no extracted-size cap =="
BOMB=$WORKDIR/bomb
mkdir -p "$BOMB/out"
python3 - "$BOMB" <<'PY'
import tarfile, io, sys
from pathlib import Path
work = Path(sys.argv[1])
payload = b"\0" * (100 * 1024 * 1024)
with tarfile.open(work / "bomb.tgz", "w:gz") as tar:
    info = tarfile.TarInfo("package/package.json")
    data = b'{"name":"bomb","version":"1.0.0"}\n'
    info.size = len(data)
    tar.addfile(info, io.BytesIO(data))
    info = tarfile.TarInfo("package/zeros.bin")
    info.size = len(payload)
    tar.addfile(info, io.BytesIO(payload))
print("compressed_bytes", (work / "bomb.tgz").stat().st_size)
PY
# Exact listing/extract commands from nix/build.sh
tar -tvzf "$BOMB/bomb.tgz" | awk '$1 !~ /^[-d]/ { exit 1 }'
tar -xzf "$BOMB/bomb.tgz" -C "$BOMB/out" --strip-components=1 --no-same-owner --no-same-permissions
echo "extracted_bytes $(du -sb "$BOMB/out" | awk '{print $1}')"
test -f "$BOMB/out/zeros.bin"
test "$(wc -c < "$BOMB/out/zeros.bin")" -eq 104857600

echo "-- portable unpack rejects the same >100MB archive --"
python3 - "$BOMB/bomb.tgz" <<'PY'
import tarfile, sys
total = 0
paths = 0
with tarfile.open(sys.argv[1], "r:gz") as archive:
    for member in archive:
        paths += 1
        total += member.size
        if paths >= 5000 or total > 100 << 20:
            print("portable limit hit: archive too large", "total", total)
            break
    else:
        raise SystemExit("portable limit did not trigger")
PY

echo
echo "all proofs completed"
