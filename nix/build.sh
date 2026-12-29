set -euo pipefail
mkdir "$out"
if [[ -n "${tarball:-}" ]]; then
  "$node/bin/node" "$inspect" "$tarball"
  tar -tvzf "$tarball" | awk '$1 !~ /^[-d]/ { exit 1 }'
  tar -xzf "$tarball" -C "$out" --strip-components=1 --no-same-owner --no-same-permissions
  if find "$out" \( -name node_modules -o -name binding.gyp -o -name '*.node' \) -print -quit | grep -q .; then
    echo "clot: bundled or native dependency" >&2
    exit 1
  fi
else
  "$clot/bin/clot" plan "$adapter" "$manifest" "$lock" "$policy" > "$out/clot-plan.json"
  if ! cmp "$planFile" "$out/clot-plan.json"; then
    echo "clot: stale plan" >&2
    exit 1
  fi
  cp "$manifest" "$out/package.json"
fi
"$node/bin/node" "$linker"
