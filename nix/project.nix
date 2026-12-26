hint:
{ project, adapter, mirror, policy, expected ? "" }:
let
  source = toString ../.;
  inherit (builtins.fromJSON (builtins.readFile hint)) defaults core;
  ready = item: builtins.all builtins.pathExists (builtins.attrNames item.context);
  prepared = import ./install.nix {
    refresh = expected != "";
    clot = builtins.appendContext core.value core.context;
    runCommand = name: inputs: buildCommand: builtins.derivation (defaults.value // inputs // {
      inherit name buildCommand;
      builder = builtins.appendContext defaults.value.builder defaults.context;
    });
  };
  install =
    if builtins ? appendContext && defaults.value.system == builtins.currentSystem
      && ready defaults && ready core
    then prepared
    else builtins.trace "clot: builder inputs unavailable, evaluating pinned flake"
      (builtins.getFlake ("path:" + source)).lib.${builtins.currentSystem}.install;
  files = { npm = "package-lock.json"; pnpm = "pnpm-lock.yaml"; bun = "bun.lock"; };
  dir = /. + project;
  tree = install {
    inherit adapter;
    manifest = dir + "/package.json";
    lock = dir + "/${files.${adapter}}";
    planFile = dir + "/${adapter}.plan.json";
    policy = /. + policy;
    mirror = /. + mirror;
  };
in
assert builtins.elem (builtins.dirOf source) [ builtins.storeDir "/nix/store" ];
assert builtins.hasAttr adapter files;
if expected == "" || tree.outPath == expected then tree
else []
