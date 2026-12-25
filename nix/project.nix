{ project, adapter, mirror, policy }:
let
  flake = builtins.getFlake ("git+file://" + toString ../.);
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
