let
  portable = import ./default.nix {};
in portable.lib.pkgs.linkFarm "clot-experiment-tools" {
  inherit (portable) python node tools clot;
  zones = portable.clot;
}
