{ mirror, leafHash, parentHash, node, context, mode ? "input" }:
assert builtins.elem mode [ "input" "floating" "named" ];
let
  fromMirror = import ../nix/archive.nix { mirror = /. + mirror; };
  package = name: integrity: dependencies: extra:
    let
      version = "1.0.0";
      item = { inherit name version; };
    in builtins.derivation ({
      name = "clot-${name}-${version}";
      system = builtins.currentSystem;
      builder = "/bin/bash";
      args = [ ../nix/build.sh ];
      PATH = "/usr/bin:/bin";
      inherit node;
      schema = 1;
      policy = ../policy.json;
      linker = ../nix/link.cjs;
      tarball = fromMirror (item // { inherit integrity; });
      identity = builtins.toJSON item;
      dependencies = builtins.toJSON dependencies;
    } // extra);
  leaf = package "clot-leaf" leafHash [] ({
    occurrence = context;
  } // (if mode != "input" then {
    __contentAddressed = true;
    outputHashAlgo = "sha256";
    outputHashMode = "recursive";
  } else {}) // (if mode == "named" then {
    name = "${builtins.hashString "sha256" context}-clot-clot-leaf-1.0.0";
  } else {}));
  parent = package "clot-parent" parentHash [
    { name = "clot-leaf"; version = "1.0.0"; path = toString leaf; }
  ] {};
in
{ inherit leaf parent; }
