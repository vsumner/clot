{ cli, verifier, node, python, host }:
let
  backend = builtins.path {
    path = ../.;
    name = "source";
    filter = path: _: path == toString ../nix || builtins.dirOf path == toString ../nix;
  };
  core = builtins.path { path = /. + verifier; name = "clot-core"; };
  runCommand = name: inputs: buildCommand: builtins.derivation ({
    inherit name node buildCommand;
    system = builtins.currentSystem;
    builder = "/bin/bash";
    args = [ "-eu" "-c" ''eval "$buildCommand"'' ];
    PATH = "/usr/bin:/bin";
  } // inputs);
  entry = import ../nix/prepare.nix { inherit backend core runCommand; };
in runCommand "clot-isolated" {
  inherit core entry python;
  binary = builtins.path { path = /. + cli; name = "clot-cli"; };
  platform = builtins.path { path = /. + host; name = "clot-host"; };
  acquisition = ../tools/acquire.py;
  resolver = ../tools/resolve.cjs;
} ''
  mkdir -p "$out/bin" "$out/share/clot/nix"
  cp "$binary" "$out/bin/clot"
  cp "$platform" "$out/share/clot/host"
  cp "$entry" "$out/share/clot/nix/project.nix"
  ln -s "$core" "$out/share/clot/core"
  cp "$resolver" "$out/share/clot/resolve.cjs"
  ln -s "$node/bin/node" "$out/share/clot/node"
  echo "#!$python -I" > "$out/bin/clot-acquire"
  cat "$acquisition" >> "$out/bin/clot-acquire"
  chmod 0555 "$out/bin/clot-acquire"
''
