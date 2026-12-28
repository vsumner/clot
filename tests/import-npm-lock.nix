{ pkgs, node, fixture ? ../fixtures/base, mirror ? ../fixtures/archives }:
let
  lock = builtins.fromJSON (builtins.readFile (fixture + "/package-lock.json"));
  pinned = pkgs.importNpmLock {
    package = builtins.fromJSON (builtins.readFile (fixture + "/package.json"));
    packageLock = lock;
    packageSourceOverrides = builtins.mapAttrs (location: entry:
      import ../nix/archive.nix { inherit mirror; } {
        name = builtins.baseNameOf location;
        inherit (entry) version integrity;
      }
    ) (builtins.removeAttrs lock.packages [ "" ]);
  };
in
pkgs.runCommand "clot-import-npm-lock" { nativeBuildInputs = [ node ]; } ''
  export HOME="$TMPDIR/home"
  mkdir -p "$HOME" "$out"
  cp ${pinned}/package*.json .
  npm ci --offline --ignore-scripts --no-fund --no-audit
  cp package.json "$out/"
  mv node_modules "$out/"
''
