{ system, python, unpack, publish, peerSource }:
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
  verifiedArchive = id: record:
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
    archive;

  instances = zone:
    let
      records = builtins.listToAttrs (map (item: { inherit (item) name; value = item; }) zone.leaves);
      providers = builtins.concatMap (item: map (p: p.name) (item.peers or [])) zone.leaves;
      outputsByName = builtins.mapAttrs (name: record:
        let
          inherit (record) version integrity;
          source = builtins.toJSON { inherit name version integrity; };
          tarball = verifiedArchive zone.id record;
          peers = record.peers or [];
        in
        if peers == [] then
          build "clot-leaf-${name}-${version}" unpack "package" ({
            inherit source tarball;
            instance = builtins.toJSON {
              inherit (record) os cpu;
              archive = integrity;
              bins = []; dependencies = []; optionalDependencies = [];
            };
            links = "[]";
          } // (if builtins.elem name providers then { bindingOwner = zone.id; } else {}))
        else
          let
            peer = builtins.head peers;
            provider = records.${peer.name};
            files = build "clot-peer-source-${name}-${version}" peerSource "source" {
              inherit source tarball;
              declaration = builtins.toJSON { inherit (peer) name spec; };
            };
          in
          assert builtins.length peers == 1 && (provider.peers or []) == [];
          assert peer.version == provider.version && peer.integrity == provider.integrity;
          assert !record.optional && !provider.optional;
          build "clot-peer-${name}-${version}" publish "zone" {
            manifest = "${files}/package.json";
            source = "${files}/index.js";
            links = builtins.toJSON [{ inherit (peer) name; path = toString outputsByName.${peer.name}; }];
          }
      ) records;
    in outputsByName;

  recipes = builtins.listToAttrs (map (zone: { name = zone.id; value = zone; }) graph.zones);
  edges = zone: let local = instances zone; in builtins.toJSON (
    map (edge: assert recipes.${edge.target}.name == edge.name;
      { inherit (edge) name; path = toString outputs.${edge.target}; }) zone.imports
    ++ map (item: { inherit (item) name; path = toString local.${item.name}; }) zone.leaves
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
