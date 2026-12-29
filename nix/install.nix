{ runCommand, clot, refresh ? false }:
{ adapter, manifest, lock, planFile, policy, mirror }:
let
  id = x: x;
  build = name: inputs: runCommand name (inputs // {
    inherit policy;
    linker = ./link.cjs;
    inspect = ./inspect-archive.cjs;
  }) ''
    bash ${./build.sh}
  '';
  plan = builtins.fromJSON (builtins.readFile planFile);
  indexed = key: value: entries:
    builtins.listToAttrs (map (entry: { name = entry.${key}; value = value entry; }) entries);
  archives = indexed "integrity" id plan.archives;
  nodes = indexed "id" id plan.instances;
  occurrences = builtins.groupBy (instance: instance.archive) plan.instances;

  source = import ./archive.nix { inherit mirror refresh; };

  links = owner: edges: builtins.toJSON (map (edge:
    let
      target = nodes.${edge.target};
      archive = archives.${target.archive};
    in
    assert edge.name == archive.name;
    {
      inherit (archive) name version;
      path = toString instances.${target.id};
      peer = adapter == "pnpm" && builtins.match "[^(]+[(]([^()]+)[)]" owner == [ edge.target ];
    }
  ) edges);

  instances = indexed "id" (instance:
    let
      archive = archives.${instance.archive};
    in
    build "clot-${archive.name}-${archive.version}" ({
      inherit (plan) schema;
      tarball = source archive;
      identity = builtins.toJSON { inherit (archive) name version; };
      dependencies = links instance.id instance.links;
    } // (if builtins.length occurrences.${instance.archive} > 1 then {
      occurrence = instance.id;
    } else {}))
  ) plan.instances;
in
assert builtins.elem adapter [ "npm" "pnpm" "bun" ];
assert plan.adapter == adapter && plan.schema == 1;
assert plan.policy == builtins.fromJSON (builtins.readFile policy);
assert plan.policy.layout == "isolated" && plan.policy.scripts == "deny";
build "clot-${adapter}-tree" {
  inherit adapter clot manifest lock planFile;
  dependencies = links "" plan.roots;
}
