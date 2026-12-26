{ system, python, unpack, publish }:
{ snapshot, mirror, expected ? "", expectedDrv ? "" }:
let
  packet = builtins.fromJSON snapshot;
  graph = builtins.fromJSON packet.plan;
  build = name: script: stage: attrs: builtins.derivation (attrs // {
    inherit name system;
    builder = python;
    args = [ "-ISB" script stage ];
    allowSubstitutes = false;
    preferLocalBuild = true;
  });
  safe = s: builtins.match "[a-z][a-z0-9-]{0,48}" s != null;
  leaf = id: record:
    let
      inherit (record) name version integrity;
      file = builtins.toPath (mirror + "/${id}/vendor/${name}.tgz");
      archive = builtins.path {
        name = "clot-zone-archive.tgz";
        path = file;
        recursive = false;
        sha256 = builtins.hashFile "sha256" file;
      };
      expected = builtins.convertHash { hash = integrity; toHashFormat = "base16"; };
    in
    assert safe id && safe name;
    assert builtins.hashFile "sha512" archive == expected;
    build "clot-leaf-${name}-${version}" unpack "package" {
      source = builtins.toJSON { inherit name version integrity; };
      instance = builtins.toJSON {
        inherit (record) os cpu;
        archive = integrity;
        bins = []; dependencies = []; optionalDependencies = [];
      };
      tarball = archive;
      links = "[]";
    };

  recipes = builtins.listToAttrs (map (zone: { name = zone.id; value = zone; }) graph.zones);
  edges = zone: builtins.toJSON (
    map (edge: assert recipes.${edge.target}.name == edge.name;
      { inherit (edge) name; path = toString outputs.${edge.target}; }) zone.imports
    ++ map (item: { inherit (item) name; path = toString (leaf zone.id item); }) zone.leaves
  );
  outputs = builtins.mapAttrs (id: zone:
    let
      entry = id == graph.entry;
      files = packet.files.${id};
      manifest = if entry then builtins.toJSON (builtins.removeAttrs
        (builtins.fromJSON files.manifest) [ "private" ]) else files.manifest;
      name = if entry then "clot-zones-tree" else "clot-zone-${id}";
    in
    assert safe id && zone.name == "@zone/${id}";
    assert builtins.hashString "sha256" manifest == zone.manifest;
    assert entry || builtins.hashString "sha256" files.source == zone.source;
    build name publish (if entry then "entry" else "zone") ({
      links = edges zone;
    } // (if entry then {
      plan = builtins.toFile "zone-plan.json" packet.plan;
    } else {
      manifest = builtins.toFile "package.json" files.manifest;
      source = builtins.toFile "index.js" files.source;
    }))
  ) recipes;
  tree = outputs.${graph.entry};
in
assert graph.version == 1 && graph.system == system && system == builtins.currentSystem;
assert expected == "" || expected == tree.outPath;
assert expectedDrv == "" || expectedDrv == tree.drvPath;
tree
