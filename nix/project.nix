hint:
{ project, adapter, mirror, policy, expected ? "", snapshot ? null }:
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
  frozen = builtins.fromJSON snapshot;
  modes = frozen.modes or null;
  input = name: field: path:
    let
      plain = builtins.path {
        name = if modes == null then name else builtins.baseNameOf path;
        path = builtins.toFile "clot-input" frozen.${field};
      };
      stored = builtins.path { inherit path; };
    in if snapshot == null then path
       else if modes == null then plain
       # For a regular file with the same basename and bytes, only the execute bit can differ.
       else if builtins.readFileType stored == "regular" && builtins.readFile stored == frozen.${field}
            && (stored != plain) == modes.${field}
       then stored else throw "clot: frozen inputs changed during install";
  tree = install {
    inherit adapter;
    manifest = input "package.json" "manifest" (dir + "/package.json");
    lock = input files.${adapter} "lock" (dir + "/${files.${adapter}}");
    planFile = input "${adapter}.plan.json" "plan" (dir + "/${adapter}.plan.json");
    policy = input "policy.json" "policy" (/. + policy);
    mirror = /. + mirror;
  };
  result = if expected == "" || tree.outPath == expected then tree else [];
in
assert builtins.elem (builtins.dirOf source) [ builtins.storeDir "/nix/store" ];
assert builtins.hasAttr adapter files;
# Selecting an attribute explicitly avoids a second stdin read during default installable lookup.
if snapshot == null then result else { locked = assert snapshot != ""; result; }
