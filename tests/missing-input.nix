{ project, adapter, mirror, policy }@args:
let
  source = (builtins.getFlake ("git+file://" + toString ../.)).outPath;
  hint = builtins.toFile "clot-missing-input.json" (builtins.toJSON {
    defaults.value.system = builtins.currentSystem;
    defaults.context = {};
    core.context."${project}/absent.drv".outputs = [ "out" ];
  });
in
import (source + "/nix/project.nix") hint args
