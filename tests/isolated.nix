{ cli, verifier, node, python }:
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
  acquisition = ../tools/acquire.py;
} ''
  mkdir -p "$out/bin" "$out/share/clot/nix"
  cp "$binary" "$out/bin/clot"
  cp "$entry" "$out/share/clot/nix/project.nix"
  ln -s "$core" "$out/share/clot/core"
  echo "#!$python -I" > "$out/bin/clot-acquire"
  cat "$acquisition" >> "$out/bin/clot-acquire"
  chmod 0555 "$out/bin/clot-acquire"
''
