{ system ? builtins.currentSystem, layered ? false, snapshot ? "", mirror ? "", expected ? "", expectedDrv ? "" }:
let
  locked = (builtins.fromJSON (builtins.readFile ../flake.lock)).nodes;
  fetch = pin: builtins.fetchTarball { inherit (pin) url; sha256 = pin.narHash; };
  pins = locked.nixpkgs.locked;
  compilerSource = locked.blood.locked;
  source = fetch pins;
  pkgs = import source { inherit system; config = {}; overlays = []; };
  inherit (pkgs) lib;
  blood = {
    aarch64-darwin = {
      filename = "blood-0.0.23-macos-arm64.tar.gz";
      hash = "sha256-8hGHioWeLCMKlSCSoQsHl5eDr8GNaKsyH06pJ8PjQ1U=";
    };
    x86_64-linux = {
      filename = "blood-0.0.23-linux-x86_64.tar.gz";
      hash = "sha256-Irx7SJZgffwNadq5HbVEFrlDZ7gWRud9EgVPaChm7Jo=";
    };
  };
  release = blood.${system};
  linux = pkgs.stdenv.hostPlatform.isLinux;
  linuxEnv = lib.optionalString linux ''
    export PATH="${pkgs.llvmPackages.clang}/bin:${pkgs.llvmPackages.lld}/bin:${pkgs.stdenv.cc.bintools}/bin:$PATH"
    export BLOOD_LIBLLVM="${pkgs.llvmPackages.llvm.lib}/lib/libLLVM.so"
  '';
  tools = pkgs.runCommand "clot-portable-blood-0.0.23" {
    archive = pkgs.fetchurl {
      url = "https://github.com/anomalyco/blood/releases/download/v0.0.23/${release.filename}";
      inherit (release) hash;
    };
  } ''
    export HOME="$TMPDIR/home" BLOOD_CACHE_DIR="$TMPDIR/cache" BLOOD_OFFLINE=1
    mkdir -p "$HOME" "$out/bin" "$out/pkg"
    cp -R ${fetch compilerSource}/pkg/yaml "$out/pkg/yaml"
    tar -xzf "$archive" -C "$out/bin" blood ${lib.optionalString (!linux) "std-store"}
    ${lib.optionalString linux ''
      ${pkgs.patchelf}/bin/patchelf --set-interpreter "${pkgs.stdenv.cc.bintools.dynamicLinker}" \
        --set-rpath "${pkgs.glibc}/lib" "$out/bin/blood"
      ${linuxEnv}
      cd ${fetch compilerSource}
      "$out/bin/blood" build --std-store "$out/bin/std-store"
    ''}
    "$out/bin/blood" --version
  '';

  readers = builtins.path { path = ../src/plan; name = "clotplan"; };
  sources = paths: lib.fileset.toSource { root = ./src; fileset = lib.fileset.unions paths; };
  compile = name: src: entry: pkgs.stdenv.mkDerivation {
    inherit name;
    dontUnpack = true;
    dontStrip = true;
    nativeBuildInputs = [ tools ];
    buildPhase = ''
      ${linuxEnv}
      export HOME="$TMPDIR/home" BLOOD_CACHE_DIR="$TMPDIR/cache" BLOOD_OFFLINE=1 BLOOD_NO_VERDICT_CACHE=1
      mkdir -p "$HOME" project
      cd project
      cp -R ${src} src
      mkdir pkg
      ${lib.optionalString (entry == "clotdriver.main") ''
        chmod u+w src
        cp -R ${readers} src/plan
        cp -R ${tools}/pkg/yaml pkg/
      ''}
      cp ${./workspace.blood} workspace.blood
      blood load --stage-only .
      blood check src
      blood lint src
      blood test --engine vm src
      blood build --release ${entry} -o clot
    '';
    installPhase = ''
      install -Dm755 clot "$out/bin/clot"
    '';
  };
  selector = sources [ ./src/select ./src/driver ];
  core = compile "clot-portable-selector" selector "clotdriver.main";
  combine = compile "clot-portable-merge" (sources [ ./src/ledger ./src/combine ]) "combine.main";
  inputs = {
    inherit system;
    python = "${pkgs.python3}/bin/python3";
    node = "${pkgs.nodejs_26}/bin/node";
    core = "${core}/bin/clot";
    builder = "${./build.py}";
    peerSource = "${./zones/peer_source.py}";
    publish = "${./zones/emit.py}";
    tsBuilder = "${./zones/ts_build.py}";
    tsSplit = "${./zones/ts_split.py}";
    tsNode = "${./zones/ts_node.py}";
    tsProfile = builtins.readFile ./node16.json;
  };
  tree = import ./tree.nix inputs { inherit snapshot mirror expected expectedDrv; };
  capture = value: { inherit value; context = builtins.getContext value; };
  recipe = builtins.hashString "sha256" (builtins.toJSON {
    inherit pins blood compilerSource;
    plan = map (p: builtins.baseNameOf (toString p)) [ selector readers ];
    files = map (builtins.hashFile "sha256") [ ./workspace.blood ./default.nix ./tree.nix ./build.py
      ./zones/peer_source.py ./zones/emit.py ./zones/ts_build.py ./zones/ts_split.py ./zones/ts_node.py ./node16.json ];
  });
  prepare = definition: parameters:
    let
      pinsFile = builtins.toFile "clot-tools.json" (builtins.unsafeDiscardStringContext
        (builtins.toJSON (builtins.mapAttrs (_: capture) parameters)));
    in builtins.toFile "clot-tree.nix" ''
    let
      pins = builtins.fromJSON (builtins.readFile ${pinsFile});
      tools = builtins.mapAttrs (_: v: builtins.appendContext v.value v.context) pins;
    in { snapshot, mirror ? "", expected ? "", expectedDrv ? "" }: {
      tree = import ${definition} tools { inherit snapshot mirror expected expectedDrv; };
      trees = import ${definition} tools { inherit snapshot expected expectedDrv; many = true; };
      providers = import ${definition} tools { inherit snapshot; many = true; providersOnly = true; };
    }
  '';
  prepared = prepare ./tree.nix inputs;
  clot = pkgs.runCommand "clot-portable" {} ''
    mkdir -p "$out/bin" "$out/share/clot"
    echo '#!${inputs.python} -ISB' > "$out/bin/clot"
    cat >> "$out/bin/clot" <<'PY'
    import os, sys
    sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
    import host
    host.execute()
    PY
    chmod 0555 "$out/bin/clot"
    cp ${./inputs.py} "$out/bin/inputs.py"
    cp ${./pnpm_workspace.py} "$out/bin/pnpm_workspace.py"
    cp ${./node16.json} "$out/bin/node16.json"
    cp ${./typescript.py} "$out/bin/typescript.py"
    cp ${./projection.py} "$out/bin/projection.py"
    cp ${./host.py} "$out/bin/host.py"
    cp ${./explain.py} "$out/bin/explain.py"
    cp ${./group_install.py} "$out/bin/group_install.py"
    ${inputs.python} -ISB -m compileall --invalidation-mode checked-hash -q "$out/bin"
    ln -s clot "$out/bin/clot-zones"
    cd "$out/share/clot"
    ln -s ${prepared} tree.nix
    ln -s ${inputs.core} select
    ln -s ${combine}/bin/clot combine
    ln -s ${inputs.node} node
    cp ${./policy.json} policy.json
    cp ${../policy.json} isolated.json
    ${inputs.node} -e '
      const builtins = require("node:module").builtinModules
      console.log(JSON.stringify({system: "${system}", recipe: "${recipe}", layered: ${builtins.toJSON layered}, builtins}))
    ' > engine.json
    cat > pins <<'EOF'
    ${builtins.unsafeDiscardOutputDependency core.drvPath}
    ${builtins.unsafeDiscardOutputDependency pkgs.python3.drvPath}
    ${builtins.unsafeDiscardOutputDependency pkgs.nodejs_26.drvPath}
    ${inputs.builder}
    ${inputs.publish}
    ${inputs.peerSource}
    ${inputs.tsBuilder}
    ${inputs.tsSplit}
    ${inputs.tsNode}
    EOF
  '';
in
assert system == builtins.currentSystem && builtins.hasAttr system blood;
{
  inherit tools core combine tree prepared clot recipe;
  lib = { inherit pkgs compile sources prepare; };
  python = pkgs.python3;
  node = pkgs.nodejs_26;
}
