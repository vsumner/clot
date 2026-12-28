let
  direct = import ./default.nix {};
  layered = import ./default.nix { layered = true; };
in direct.lib.pkgs.linkFarm "clot-depth-tools" {
  inherit (direct) python node tools clot;
  layered = layered.clot;
}
