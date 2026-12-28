{ checkout, nixpkgs, blood, twins }:
let
  repo = /. + checkout;
  system = "aarch64-darwin";
  pkgs = import (/. + nixpkgs) { inherit system; };
  inputs = { nixpkgs = /. + nixpkgs; blood = builtins.storePath blood; };
  outputs = (import (repo + "/flake.nix")).outputs inputs;
  packages = outputs.packages.${system};
  inherit (packages.npm) clot;
  inspect = value: {
    root = value.outPath;
    derivation = value.drvPath;
  };
  fixture = label: adapter: directory:
    let
      file = { npm = "package-lock.json"; bun = "bun.lock"; pnpm = "pnpm-lock.yaml"; }.${adapter};
      args = {
        inherit adapter;
        manifest = directory + "/package.json";
        lock = directory + "/${file}";
        policy = repo + "/policy.json";
        mirror = repo + "/fixtures/archives";
        planFile = directory + "/${adapter}.plan.json";
      };
      tracedCommand = mode: name: attrs: script:
        let
          value = pkgs.runCommand name (attrs // { node = packages.node; }) script;
          record = builtins.toJSON ((inspect value) // { inherit label mode; });
        in if attrs ? identity then builtins.trace ("clot-package " + record) value else value;
      makeInstaller = import (repo + "/nix/install.nix");
      traced = makeInstaller { inherit clot; runCommand = tracedCommand "packages"; };
      result = inspect (traced args);
      plain = inspect (outputs.lib.${system}.install args);
      supportsRefresh = (builtins.functionArgs makeInstaller) ? refresh;
      refreshed = makeInstaller { inherit clot; runCommand = tracedCommand "refreshed"; refresh = true; };
    in
    assert plain == result;
    assert !supportsRefresh || inspect (refreshed args) == plain;
    result // { inherit supportsRefresh; };
  make = scenario: pkgs.lib.genAttrs [ "npm" "pnpm" "bun" ] (manager:
    fixture "${manager}-${scenario}" manager (repo + "/fixtures/${scenario}"));
in { report = {
  release = inspect packages.clot;
  importNpmLock = inspect packages.import-npm-lock;
  validator = inspect clot;
  tools = packages.tools.outPath;
  references = packages.references.outPath;
  trees = pkgs.lib.mapAttrs' (k: v: pkgs.lib.nameValuePair "${k}-base" v) (make "base")
    // pkgs.lib.mapAttrs' (k: v: pkgs.lib.nameValuePair "${k}-change" v) (make "change")
    // { pnpm-peers = fixture "pnpm-peers" "pnpm" (repo + "/fixtures/peers");
         npm-twins = fixture "npm-twins" "npm" (/. + twins); };
}; }
