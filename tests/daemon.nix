{ project, adapter, mirror, policy, revision }:
let
  flake = builtins.getFlake ("git+file://" + toString ../. + "?rev=" + revision);
  directory = /. + project;
  lock = { npm = "package-lock.json"; pnpm = "pnpm-lock.yaml"; bun = "bun.lock"; }.${adapter};
  tree = flake.lib.${builtins.currentSystem}.install {
    inherit adapter;
    manifest = directory + "/package.json";
    lock = directory + "/${lock}";
    planFile = directory + "/${adapter}.plan.json";
    policy = /. + policy;
    mirror = /. + mirror;
  };
in {
  identity = { inherit (tree) drvPath; path = tree.outPath; };
}
