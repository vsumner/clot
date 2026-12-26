{ system, python, builder, core, node, publish, peerSource }:
{ snapshot, mirror, expected ? "", expectedDrv ? "" }:
let
  data = builtins.fromJSON snapshot;
  graph = builtins.fromJSON data.plan;
  build = name: script: stage: inputs: builtins.derivation (inputs // {
    inherit name system;
    builder = python;
    args = [ "-ISB" script stage ];
    allowSubstitutes = false;
    preferLocalBuild = true;
  });
  index = key: list: builtins.listToAttrs (map (value: { name = value.${key}; inherit value; }) list);
  safe = s: builtins.match "[a-z][a-z0-9-]{0,48}" s != null;
  validName = s: builtins.match "(@[a-z0-9][a-z0-9._-]*/)?[a-z0-9][a-z0-9._-]*" s != null;
  archive = owner: vendor: record:
    let
      inherit (record) name integrity;
      digest = builtins.convertHash { hash = integrity; toHashFormat = "base16"; };
      path = builtins.toPath (if vendor then mirror + "/${owner}/vendor/${name}.tgz"
                              else (data.registry or mirror) + "/${digest}.tgz");
      stored = builtins.path {
        name = if vendor then "clot-zone-archive.tgz" else "clot-archive.tgz";
        inherit path;
        recursive = false;
        sha256 = builtins.hashFile "sha256" path;
      };
    in
    assert !vendor || (safe owner && safe name);
    assert builtins.match "sha512-[A-Za-z0-9+/]{86}==" integrity != null;
    if builtins.hashFile "sha512" stored != digest then throw "clot: archive integrity mismatch"
    else stored;

  recipes = index "id" graph.zones;
  realize = id: zone:
    let
      entry = id == graph.entry;
      graphForZone = zone.packages;
      vendor = graphForZone.adapter == "npm-v3-vendor";
      instances = index "id" graphForZone.instances;
      archives = index "integrity" graphForZone.archives;
      sourceOf = key: archives.${instances.${key}.archive};
      providers = builtins.concatMap (i: map (p: p.name) (i.peers or [])) graphForZone.instances;
      packageLink = key:
        let inherit (sourceOf key) name; in
        assert key == "node_modules/${name}";
        { inherit name; inherit (instances.${key}) bins; path = toString packages.${key}; };

      packages = builtins.mapAttrs (key: instance:
        let
          record = sourceOf key;
          inherit (record) name version;
          label = builtins.replaceStrings [ "@" "/" ] [ "" "-" ] name;
          source = builtins.toJSON record;
          tarball = archive id vendor record;
          peers = instance.peers or [];
        in
        assert validName name && builtins.match "[0-9]+[.][0-9]+[.][0-9]+" version != null;
        if peers != [] then
          let
            peer = builtins.head peers;
            provider = "node_modules/${peer.name}";
            files = build "clot-peer-source-${name}-${version}" peerSource "source" {
              inherit source tarball;
              declaration = builtins.toJSON { inherit (peer) name spec; };
            };
          in
          assert vendor && builtins.length peers == 1 && instance.links == [ provider ];
          assert (instances.${provider}.peers or []) == [];
          assert (sourceOf provider) == { inherit (peer) name version integrity; };
          build "clot-peer-${name}-${version}" publish "zone" {
            manifest = "${files}/package.json";
            source = "${files}/index.js";
            links = builtins.toJSON [ (packageLink provider) ];
          }
        else build (if vendor then "clot-leaf-${name}-${version}" else "clot-pkg-${label}-${version}")
          builder "package" ({
            inherit source tarball;
            instance = builtins.toJSON (if vendor then builtins.removeAttrs instance [ "id" "links" ] else instance);
            links = builtins.toJSON (map packageLink instance.links);
          } // (if builtins.elem name providers then { bindingOwner = zone.id; } else {}))
      ) instances;

      imports = map (edge:
        assert edge.owner == id && recipes.${edge.target}.name == edge.name;
        { inherit (edge) name; path = toString outputs.${edge.target}; }
      ) zone.imports;
      links = builtins.toJSON (imports ++ map packageLink graphForZone.layout);
      files = data.files.${id};
      manifest = if entry then builtins.toJSON (builtins.removeAttrs
        (builtins.fromJSON files.manifest) [ "private" ]) else files.manifest;
      name = if entry then "clot-zones-tree" else "clot-zone-${id}";
      plan = builtins.toFile "clot-plan.json" data.plan;
    in
    assert safe id && graphForZone.schema == 2 && graphForZone.system == system;
    assert (vendor || graphForZone.adapter == "npm-v3-flat");
    assert graphForZone.layout == builtins.attrNames instances;
    if entry && !vendor then
      assert zone.imports == [] && builtins.length graph.zones == 1;
      build "clot-portable-tree" builder "tree" {
        inherit core node plan links;
        manifest = builtins.toFile "package.json" data.manifest;
        upstream = builtins.toFile "package-lock.json" data.upstream;
        policy = builtins.toFile "policy.json" data.policy;
      }
    else
      assert (if vendor then zone.name == "@zone/${id}" else safe zone.name);
      assert builtins.hashString "sha256" manifest == zone.manifest;
      assert entry || builtins.hashString "sha256" files.source == zone.source;
      build name publish (if entry then "entry" else "zone") ({
        inherit links;
      } // (if entry then { inherit plan; } else {
        manifest = builtins.toFile "package.json" files.manifest;
        source = builtins.toFile "index.js" files.source;
      } // (if vendor then {} else { main = "app.js"; policy = zone.policy; })));
  outputs = builtins.mapAttrs realize recipes;
  tree = outputs.${graph.entry};
in
assert system == builtins.currentSystem && graph.system == system && graph.version == 2;
assert builtins.length graph.zones == builtins.length (builtins.attrNames recipes);
if (expected != "" && expected != tree.outPath) || (expectedDrv != "" && expectedDrv != tree.drvPath)
then throw "clot: selected derivation differs from lock" else tree
