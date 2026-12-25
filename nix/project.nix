{ project, adapter, mirror, policy }:
let
  source = toString ../.;
  flake = assert builtins.match "/nix/store/[^/]+" source != null;
    builtins.getFlake ("path:" + source);
  files = { npm = "package-lock.json"; pnpm = "pnpm-lock.yaml"; bun = "bun.lock"; };
  dir = /. + project;
in
assert builtins.hasAttr adapter files;
flake.lib.${builtins.currentSystem}.install {
  inherit adapter;
  manifest = dir + "/package.json";
  lock = dir + "/${files.${adapter}}";
  planFile = dir + "/${adapter}.plan.json";
  policy = /. + policy;
  mirror = /. + mirror;
}
