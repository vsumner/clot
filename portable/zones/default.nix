{ snapshot ? "", mirror ? "" }:
let
  base = import ../default.nix {};
  inherit (base.lib) pkgs compile sources prepare;
  system = builtins.currentSystem;
  core = compile "clot-zone-plan" (sources [ ../src/zoneplan ../src/zonedrive ]) "zonedrive.main";
  inputs = {
    inherit system;
    python = "${pkgs.python3}/bin/python3";
    unpack = "${../build.py}";
    peerSource = "${./peer_source.py}";
    publish = "${./emit.py}";
  };
  prepared = prepare ./tree.nix inputs;
  clot = pkgs.runCommand "clot-zones" {} ''
    mkdir -p "$out/bin" "$out/share/clot"
    echo '#!${inputs.python} -ISB' > "$out/bin/clot-zones"
    cat ${./main.py} >> "$out/bin/clot-zones"
    chmod 0555 "$out/bin/clot-zones"
    cp ${../host.py} "$out/bin/effects.py"
    cp ${./npm.py} "$out/bin/npm_zone.py"
    cd "$out/share/clot"
    ln -s ${prepared} tree.nix
    ln -s ${core}/bin/clot select
    ${base.node}/bin/node -e '
      const builtins = require("node:module").builtinModules
      console.log(JSON.stringify({system: "${system}", builtins}))
    ' > engine.json
    cat > pins <<'EOF'
    ${builtins.unsafeDiscardOutputDependency pkgs.python3.drvPath}
    ${inputs.unpack}
    ${inputs.publish}
    ${inputs.peerSource}
    EOF
  '';
in {
  inherit core clot prepared;
  tree = import ./tree.nix inputs { inherit snapshot mirror; };
}
