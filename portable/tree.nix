tools:
{ snapshot, mirror, expected ? "", expectedDrv ? "" }:
let
  data = builtins.fromJSON snapshot;
  graph = builtins.fromJSON data.plan;
  inherit (tools) system python builder core node;
  build = name: stage: inputs: builtins.derivation (inputs // {
    inherit name system;
    builder = python;
    args = [ "-ISB" builder stage ];
    allowSubstitutes = false;
    preferLocalBuild = true;
  });

  index = key: list: builtins.listToAttrs (map (value: { name = value.${key}; inherit value; }) list);
  archives = index "integrity" graph.archives;
  instances = index "id" graph.instances;
  archive = integrity:
    let
      digest = builtins.convertHash { hash = integrity; toHashFormat = "base16"; };
      path = builtins.toPath (mirror + "/" + digest + ".tgz");
      stored = builtins.path {
        name = "clot-archive.tgz";
        inherit path;
        recursive = false;
        sha256 = builtins.hashFile "sha256" path;
      };
    in
    assert builtins.match "sha512-[A-Za-z0-9+/]{86}==" integrity != null;
    if builtins.hashFile "sha512" stored != digest then throw "clot: archive integrity mismatch"
    else stored;

  edges = ids: builtins.toJSON (map (id:
    let
      instance = instances.${id};
      inherit (archives.${instance.archive}) name;
    in
    assert "node_modules/${name}" == id;
    { inherit name; inherit (instance) bins; path = toString packages.${id}; }
  ) ids);
  packages = builtins.mapAttrs (id: instance:
    let
      source = archives.${instance.archive};
      label = builtins.replaceStrings [ "@" "/" ] [ "" "-" ] source.name;
    in
    assert builtins.match "(@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*" source.name != null;
    assert builtins.match "[0-9]+[.][0-9]+[.][0-9]+" source.version != null;
    build "clot-pkg-${label}-${source.version}" "package" {
      source = builtins.toJSON source;
      instance = builtins.toJSON instance;
      tarball = archive instance.archive;
      links = edges instance.links;
    }
  ) instances;
  root = build "clot-portable-tree" "tree" {
    inherit core node;
    manifest = builtins.toFile "package.json" data.manifest;
    upstream = builtins.toFile "package-lock.json" data.upstream;
    policy = builtins.toFile "policy.json" data.policy;
    plan = builtins.toFile "clot-plan.json" data.plan;
    links = edges graph.layout;
  };
in
assert system == builtins.currentSystem && graph.system == system;
assert graph.schema == 2 && graph.adapter == "npm-v3-flat";
assert graph.layout == builtins.attrNames instances;
if (expected != "" && expected != root.outPath) || (expectedDrv != "" && expectedDrv != root.drvPath)
then throw "clot: selected derivation differs from lock" else root
