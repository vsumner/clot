{ backend, core, runCommand }:
let
  capture = value: {
    inherit value;
    context = builtins.getContext (builtins.toJSON value);
  };
  template = (runCommand "clot-template" {} "").drvAttrs;
  metadata = builtins.toJSON {
    defaults = capture (builtins.removeAttrs template [ "name" "buildCommand" ]);
    core = capture (toString core);
  };
  hint = builtins.toFile "clot-builder.json" (builtins.unsafeDiscardStringContext metadata);
in
builtins.toFile "project.nix" "import ${backend}/nix/project.nix ${hint}\n"
