{ mirror, refresh ? false }: archive:
let
  inherit (archive) name version integrity;
  filename = "${name}-${version}.tgz";
  path = mirror + "/${filename}";
  flat = {
    name = filename;
    inherit path;
    recursive = false;
  };
  stored = builtins.path (flat // (if refresh then {
    sha256 = builtins.hashFile "sha256" path;
  } else {}));
  expected = builtins.convertHash { hash = integrity; toHashFormat = "base16"; };
in
assert builtins.match "[a-z0-9][a-z0-9._-]{0,213}" name != null && name != "node_modules";
assert builtins.match "[0-9]+\\.[0-9]+\\.[0-9]+" version != null;
if !builtins.pathExists path then throw "clot: missing archive ${filename}"
else if builtins.hashFile "sha512" stored != expected then throw "clot: integrity mismatch for ${filename}"
else stored
