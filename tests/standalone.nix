{ installer, hint, project, mirror, policy }:
let
  inherit (builtins.fromJSON (builtins.readFile (/. + hint))) defaults;
  make = name: inputs: buildCommand: builtins.derivation (defaults.value // inputs // {
    inherit name buildCommand;
    builder = builtins.appendContext defaults.value.builder defaults.context;
  });
  runCommand = name: inputs: script:
    if inputs ? adapter then make name (builtins.removeAttrs inputs [ "lock" "clot" ]) ''
      mkdir "$out"
      cp "$manifest" "$out/package.json"
      cp "$planFile" "$out/clot-plan.json"
      "$node/bin/node" "$linker"
    '' else make name inputs script;
  install = import (/. + installer) { inherit runCommand; clot = null; };
  dir = /. + project;
  planFile = dir + "/clot.lock";
in install {
  inherit planFile;
  adapter = (builtins.fromJSON (builtins.readFile planFile)).adapter;
  manifest = dir + "/package.json";
  lock = null;
  mirror = /. + mirror;
  policy = /. + policy;
}
