let
  portable = import ./default.nix {};
  zones = import ./zones/default.nix {};
in portable.lib.pkgs.linkFarm "clot-experiment-tools" {
  inherit (portable) python node tools clot;
  zones = zones.clot;
}
