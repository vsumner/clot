{ system, python, builder, core, node, publish, peerSource, tsBuilder, tsSplit, tsNode, tsProfile }:
{ snapshot, mirror ? "", expected ? "", expectedDrv ? "", many ? false, providersOnly ? false }:
let
  parse = { snapshot, mirror, expected ? "", expectedDrv ? "", interfaces ? {} }:
    let data = builtins.fromJSON snapshot;
    in { inherit data mirror expected expectedDrv interfaces; graph = builtins.fromJSON data.plan; };
  requests = if many then builtins.fromJSON snapshot else [{ inherit snapshot mirror expected expectedDrv; }];
  jobs = map parse requests;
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
  archive = job: owner: adapter: record:
    let
      inherit (job) data mirror;
      inherit (record) name version integrity;
      vendor = builtins.elem adapter [ "npm-v3-vendor" "pnpm-v9-file" ];
      digest = builtins.convertHash { hash = integrity; toHashFormat = "base16"; };
      path = builtins.toPath (if vendor then mirror + "/${owner}/vendor/${name}.tgz"
                              else if builtins.elem adapter [ "npm-v3-flat" "pnpm-v9-compiler" ] then (data.registry or mirror) + "/${digest}.tgz"
                              else data.registry + "/${name}-${version}.tgz");
      stored = builtins.path {
        name = if vendor then "clot-zone-archive.tgz" else "clot-archive.tgz";
        inherit path;
        recursive = false;
        sha256 = builtins.hashFile "sha256" path;
      };
    in
    assert !vendor || (safe owner && safe name);
    assert builtins.match "sha512-[A-Za-z0-9+/]{86}==" integrity != null;
    {
      name = builtins.toJSON [ vendor path digest ];
      value = if builtins.hashFile "sha512" stored != digest then throw "clot: archive integrity mismatch"
              else stored;
    };
  declarations = job: builtins.concatMap
    (zone: map (archive job (zone.origin or zone.id) zone.packages.adapter) zone.packages.archives) job.graph.zones;
  verified = builtins.listToAttrs (builtins.concatMap declarations jobs);

  project = job:
    let
      inherit (job) data graph expected expectedDrv;
      recipes = index "id" graph.zones;
      profile = builtins.fromJSON tsProfile;
      node16 = graph ? solution && builtins.any (r: r.key == "tsconfig.base.json" && r.digest == profile.base)
        (builtins.head graph.solution).files;
      live = graph ? workspace && (builtins.head graph.workspace).mode == "live";
      pins = builtins.filter (zone: zone.packages.adapter == "pnpm-v9-file") graph.zones;
      independent = builtins.length (builtins.filter (z: z.packages.adapter == "npm-v3-flat") graph.zones) > 1;
      realize = id: zone:
        let
          entry = id == graph.entry;
          graphForZone = zone.packages;
          inherit (graphForZone) adapter;
          file = adapter == "pnpm-v9-file";
          directory = adapter == "pnpm-v9-directory";
          vendor = file || adapter == "npm-v3-vendor";
          isolated = builtins.elem adapter [ "npm" "pnpm" "bun" ];
          occurrences = builtins.groupBy (slot: slot.archive) graphForZone.instances;
          instances = index "id" graphForZone.instances;
          archives = index "integrity" graphForZone.archives;
          sourceOf = key: archives.${instances.${key}.archive};
          packageLink = key:
            let inherit (sourceOf key) name; in
            assert isolated || key == "node_modules/${name}";
            { inherit name; inherit (instances.${key}) bins; path = toString packages.${key}; };

          packages = builtins.mapAttrs (key: instance:
            let
              record = sourceOf key;
              inherit (record) name version;
              label = builtins.replaceStrings [ "@" "/" ] [ "" "-" ] name;
              slot = builtins.hashString "sha256" (builtins.toJSON [ key record.integrity ]);
              output = if file then "clot-${id}-${label}-${version}"
                       else if vendor then "clot-leaf-${name}-${version}"
                       else if independent then "clot-slot-${id}-${slot}"
                       else "clot-pkg-${label}-${version}";
              source = builtins.toJSON record;
              tarball = verified.${(archive job (zone.origin or id) adapter record).name};
              peers = instance.peers or [];
            in
            assert validName name && builtins.match "[0-9]+[.][0-9]+[.][0-9]+" version != null;
            if peers != [] then
              let
                peer = builtins.head peers;
                provider = if isolated then "${peer.name}@${peer.version}" else "node_modules/${peer.name}";
                files = build "clot-peer-source-${name}-${version}" peerSource "source" {
                  inherit source tarball;
                  declaration = builtins.toJSON { inherit (peer) name spec; inherit (instance) dependencies; };
                };
              in
              assert (vendor || isolated) && builtins.length peers == 1 && builtins.elem provider instance.links;
              assert (instances.${provider}.peers or []) == [];
              assert (sourceOf provider) == { inherit (peer) name version integrity; };
              build "clot-peer-${name}-${version}" publish "zone" {
                manifest = "${files}/package.json";
                source = "${files}/index.js";
                links = builtins.toJSON (map packageLink instance.links);
              }
            else build output builder "package" ({
                inherit source tarball;
                instance = builtins.toJSON (if vendor || isolated then builtins.removeAttrs instance [ "id" "links" ] else instance);
                links = builtins.toJSON (map packageLink instance.links);
              } // (if vendor then { bindingOwner = zone.id; }
                    else if isolated && builtins.length occurrences.${record.integrity} > 1 then { occurrence = key; }
                    else {}))
          ) instances;

          imports = map (edge:
            assert edge.owner == id && recipes.${edge.target}.name == edge.name;
            { inherit (edge) name; path = toString outputs.${edge.target}; }
          ) zone.imports;
          links = builtins.toJSON (if live && entry then
            map (pin: { name = pin.id; path = toString outputs.${pin.id}; }) pins
            else imports ++ map packageLink graphForZone.layout);
          files = data.files.${zone.origin or id};
          manifest = if entry && !directory then builtins.toJSON (builtins.removeAttrs
            (builtins.fromJSON files.manifest) [ "private" ]) else files.manifest;
          name = if entry then "clot-zones-tree" else "clot-zone-${id}";
          plan = builtins.toFile "clot-plan.json" data.plan;
        in
        assert safe id && graphForZone.schema == 2 && graphForZone.system == system;
        assert vendor || directory || isolated || builtins.elem adapter [ "npm-v3-flat" "pnpm-v9-compiler" ];
        assert (file || directory) == (graph ? workspace);
        assert isolated || graphForZone.layout == builtins.attrNames instances;
        assert !isolated || (entry && zone.imports == [] && builtins.length graph.zones == 1);
        if adapter == "pnpm-v9-compiler" then
          assert graph ? solution && id == "compiler" && zone.imports == [];
          if node16 then
            assert graphForZone.archives == profile.archives;
            assert graphForZone.layout == map (p: "node_modules/${p.name}") profile.archives;
            packages."node_modules/typescript" // {
              ambient = packages."node_modules/@types/node";
              undici = packages."node_modules/undici-types";
            }
          else
          assert graphForZone.archives == [ {
            name = "typescript"; version = "5.8.3";
            integrity = "sha512-p1diW6TqL9L07nNxvRMM7hMMw4c5XOo/1ibL4aAIGmSAt9slTE1Xgw5KWuof2uTOvCg9BY7ZRi+GaF+7sfgPeQ==";
          } ];
          assert graphForZone.layout == [ "node_modules/typescript" ];
          packages."node_modules/typescript"
        else if file then
          assert !entry && zone.imports == [] && builtins.length graphForZone.layout == 1;
          assert id == "pin-${zone.origin}" && graphForZone.layout == [ "node_modules/${zone.name}" ];
          packages."node_modules/${zone.name}"
        else if entry && adapter == "npm-v3-flat" then
          assert zone.imports == [] && builtins.length graph.zones == 1;
          build "clot-portable-tree" builder "tree" {
            inherit core node plan links;
            manifest = builtins.toFile "package.json" data.manifest;
            upstream = builtins.toFile "package-lock.json" data.upstream;
            policy = builtins.toFile "policy.json" data.policy;
          }
        else
          assert (if vendor then zone.name == "@zone/${id}" else validName zone.name);
          assert builtins.hashString "sha256" manifest == zone.manifest;
          assert entry || (!live && builtins.hashString "sha256" files.source == zone.source);
          build name publish (if entry then "entry" else "zone") ({
            inherit links;
          } // (if entry then { inherit plan; } else {
            manifest = builtins.toFile "package.json" files.manifest;
            source = builtins.toFile "index.js" files.source;
          } // (if vendor || directory then {} else { main = "app.js"; policy = zone.policy; })));
      outputs = builtins.mapAttrs realize recipes;
      solution = let
        spec = builtins.head graph.solution;
        liveSolution = spec.mode == "live";
        files = data.files;
        pinsByKey = index "key" spec.files;
        file = k: assert pinsByKey.${k}.present && builtins.hashString "sha256" files.${k} == pinsByKey.${k}.digest;
          files.${k};
        subset = keep: builtins.listToAttrs (map (key: { name = key; value = file key; })
          (builtins.filter keep (builtins.attrNames files)));
        packet = values: builtins.toFile "clot-ts-files.json" (builtins.toJSON values);
        compiler = outputs.compiler;
        members = builtins.removeAttrs recipes [ "root" "compiler" ];
        toolInputs = if node16 then { inherit (compiler) ambient undici; } else {};
        projectScript = if node16 then tsNode else tsBuilder;
        depsOf = id: map (e: assert e.owner == id && members.${e.target}.name == e.name;
            { key = e.target; }) members.${id}.imports;
        reach = id: builtins.sort builtins.lessThan (map (v: v.key)
          (builtins.genericClosure { startSet = depsOf id; operator = v: depsOf v.key; }));
        scopedProject = id: (members.${id}.origin == "packages/${id}" && safe id &&
          builtins.match "@[a-z0-9][a-z0-9._-]*/${id}" members.${id}.name != null);
        projectOf = id: zone:
          let
            inputs = subset (k: (node16 && k == "package.json") || k == "tsconfig.base.json" ||
              builtins.match "packages/${id}/.+" k != null);
            edge = e: assert e.owner == id && recipes.${e.target}.name == e.name;
              { name = e.name; value = toString (if e.target == "compiler" then compiler else projects.${e.target}); };
          in
          assert (if node16 then scopedProject id else safe id && zone.origin == "packages/${id}" && zone.name == id);
          assert zone.packages.adapter == "pnpm-v9-project";
          build "clot-zone-${id}" projectScript "member" (toolInputs // (if node16 then {
            references = builtins.toJSON (builtins.listToAttrs
              (map (name: { inherit name; value = toString projects.${name}; }) (reach id)));
          } else {}) // {
            inherit id node compiler;
            packet = packet inputs;
            links = builtins.toJSON (builtins.listToAttrs (map edge zone.imports));
          });
        stages = index "consumer" (spec.compilations or []);
        leaves = builtins.removeAttrs members (builtins.attrNames stages);
        projects = builtins.mapAttrs projectOf leaves;
        paths = builtins.mapAttrs (_: toString) projects;
        compile = id: stage:
          let
            providerFiles = name:
              let prefix = "packages/${name}/";
              in assert (if node16 then scopedProject name else leaves ? ${name});
                { "${prefix}package.json" = file (prefix + "package.json");
                  "${prefix}tsconfig.json" = file (prefix + "tsconfig.json");
                } // job.interfaces.${name};
            own = subset (k: k == "tsconfig.base.json" || builtins.match "packages/${id}/.+" k != null);
            projected = builtins.foldl' (acc: name: acc // providerFiles name) own stage.providers;
            imports = map (e: e.target) members.${id}.imports;
          in
          assert (if node16 then scopedProject id else
            safe id && members.${id}.origin == "packages/${id}" && members.${id}.name == id);
          assert stage.providers == (if node16 then reach id else builtins.filter (n: n != "compiler") imports);
          build "clot-ts-compile-${id}" splitScript "compile" (toolInputs // {
            inherit id node compiler;
            links = builtins.toJSON imports;
            packet = packet projected;
          });
        splitScript = if node16 then tsNode else tsSplit;
        emit = builtins.mapAttrs compile stages;
        required = builtins.attrNames (leaves // builtins.listToAttrs (builtins.concatMap
          (s: map (name: { inherit name; value = true; }) s.providers) (builtins.attrValues stages)));
        ready = builtins.filter (name: !(builtins.hasAttr name job.interfaces) &&
          builtins.all (p: builtins.hasAttr p job.interfaces) (stages.${name}.providers or [])) required;
        next = builtins.listToAttrs (map (name: { inherit name;
          value = paths.${name} or (toString emit.${name}); }) ready);
      in
      assert graph.entry == "root" && builtins.length graph.solution == 1;
      assert liveSolution || spec.mode == "frozen";
      assert builtins.attrNames pinsByKey == builtins.attrNames files;
      assert builtins.length spec.files == builtins.length (builtins.attrNames files);
      assert builtins.all (k: builtins.isString (file k)) (builtins.attrNames files);
      assert node16 || pinsByKey."tsconfig.base.json".digest == "6165547b63c0551f8f4b7ef81ac0f02ea10459c1ac736905ea926b11b0b24e60";
      assert recipes.compiler.packages.adapter == "pnpm-v9-compiler";
      if providersOnly then assert stages != {} && !liveSolution && ready != []; next
      else if stages != {} && !many then throw "clot: frozen compilation requires providers then trees"
      else if stages != {} then
        assert !liveSolution && required == builtins.attrNames job.interfaces;
        build "clot-zones-tree" splitScript "bind" (toolInputs // {
          inherit compiler;
          plan = builtins.toFile "clot-plan.json" data.plan;
          packet = packet files;
          projects = builtins.toJSON paths;
          compiled = builtins.toJSON (builtins.mapAttrs (_: toString) emit);
        })
      else build "clot-zones-tree" projectScript "solution" (toolInputs // {
        inherit compiler;
        plan = builtins.toFile "clot-plan.json" data.plan;
        packet = packet (if liveSolution then {} else subset (k: builtins.match "[^/]+" k != null));
        projects = builtins.toJSON (if liveSolution then {} else paths);
      });
      tree = if graph ? solution then solution else outputs.${graph.entry};
    in
    assert system == builtins.currentSystem && graph.system == system && graph.version == 2;
    assert builtins.length graph.zones == builtins.length (builtins.attrNames recipes);
    if providersOnly then assert graph ? solution; tree
    else if (expected != "" && expected != tree.outPath) || (expectedDrv != "" && expectedDrv != tree.drvPath)
    then throw "clot: selected derivation differs from lock" else tree;
in
assert !many || (expected == "" && expectedDrv == "");
if providersOnly then build "clot-zones-tree" tsSplit "index" {
  projects = builtins.toJSON (map project jobs);
} else if many then map project jobs else project (builtins.head jobs)
