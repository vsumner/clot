{ project, tool, mirror }:
let
  flake = builtins.getFlake ("git+file://" + toString ../.);
  system = builtins.currentSystem;
  pkgs = import flake.inputs.nixpkgs { inherit system; };
  fixture = /. + project;
  archives = /. + mirror;
in
if tool == "clot-nix" then
  flake.lib.${system}.install {
    adapter = "npm";
    manifest = fixture + "/package.json";
    lock = fixture + "/package-lock.json";
    planFile = fixture + "/npm.plan.json";
    policy = ../policy.json;
    mirror = archives;
  }
else
  assert tool == "importNpmLock";
  import ./import-npm-lock.nix {
    inherit pkgs fixture;
    mirror = archives;
    node = pkgs.nodejs_26;
  }
