{
  description = "Clot frozen installer experiment";
  inputs = {
    nixpkgs.url = "tarball+https://codeload.github.com/NixOS/nixpkgs/tar.gz/c6886d43ba48ee635b6fdd0959ce725b4d72efd2";
    blood = {
      url = "tarball+https://codeload.github.com/anomalyco/blood/tar.gz/refs/tags/v0.0.23";
      flake = false;
    };
  };

  outputs = { nixpkgs, blood, ... }:
    let
      system = "aarch64-darwin";
      pkgs = import nixpkgs { inherit system; };
      tools = pkgs.runCommand "blood-0.0.23" {
        archive = pkgs.fetchurl {
          url = "https://github.com/anomalyco/blood/releases/download/v0.0.23/blood-0.0.23-macos-arm64.tar.gz";
          hash = "sha256-8hGHioWeLCMKlSCSoQsHl5eDr8GNaKsyH06pJ8PjQ1U=";
        };
      } ''
        mkdir -p "$out/bin" "$out/pkg"
        tar -xzf "$archive" -C "$out/bin" blood std-store
        cp -R ${blood}/pkg/{yaml,verify} "$out/pkg/"
        "$out/bin/blood" --version
      '';
      backend = pkgs.lib.fileset.toSource {
        root = ./.;
        fileset = pkgs.lib.fileset.unions [ ./flake.nix ./flake.lock ./nix ./src ./workspace.blood ];
      };
      compile = name: source: entry: pkgs.stdenv.mkDerivation {
        inherit name;
        dontUnpack = true;
        dontStrip = true;
        nativeBuildInputs = [ tools ];
        buildPhase = ''
          export HOME="$TMPDIR/home" BLOOD_CACHE_DIR="$TMPDIR/cache" BLOOD_OFFLINE=1
          mkdir -p "$HOME" project
          cd project
          cp -R ${source} src
          cp -R ${tools}/pkg pkg
          cp ${./workspace.blood} workspace.blood
          blood load --stage-only .
          blood check src
          blood lint src
          blood test --engine vm src
          blood build --release ${entry} -o clot
        '';
        installPhase = ''
          install -Dm755 clot "$out/bin/clot"
        '';
      };
      validationSource = pkgs.lib.fileset.toSource {
        root = ./src;
        fileset = pkgs.lib.fileset.unions [ ./src/plan ./src/verify ];
      };
      core = compile "clot-core" validationSource "clotverify.main";
      cli = compile "clot-cli" ./src "clot.main";
      runCommand = name: inputs: pkgs.runCommand name (inputs // { inherit node; });
      entry = import ./nix/prepare.nix { inherit backend core runCommand; };
      host = pkgs.runCommandCC "clot-host" {} ''
        $CC -std=c11 -O2 -Wall -Wextra -Werror -o "$out" ${./tools/host.c}
      '';
      clot = pkgs.runCommand "clot" {} ''
        install -Dm755 ${cli}/bin/clot "$out/bin/clot"
        install -Dm755 ${host} "$out/share/clot/host"
        install -Dm444 ${entry} "$out/share/clot/nix/project.nix"
        install -Dm444 ${./tools/resolve.cjs} "$out/share/clot/resolve.cjs"
        ln -s ${node}/bin/node "$out/share/clot/node"
      '';
      node = pkgs.nodejs_26;
      install = import ./nix/install.nix { inherit runCommand; clot = core; };
      inputsFor = scenario: adapter:
        let
          dir = ./fixtures + "/${scenario}";
          files = { npm = "package-lock.json"; pnpm = "pnpm-lock.yaml"; bun = "bun.lock"; };
        in {
          inherit adapter;
          manifest = dir + "/package.json";
          lock = dir + "/${files.${adapter}}";
          planFile = dir + "/${adapter}.plan.json";
          policy = ./policy.json;
          mirror = ./fixtures/archives;
        };
      fixture = scenario: adapter: install (inputsFor scenario adapter);
      trees = scenario: pkgs.lib.genAttrs [ "npm" "pnpm" "bun" ] (fixture scenario);
    in {
      lib.${system}.install = install;
      checks.${system} = trees "base" // { pnpm-peers = fixture "peers" "pnpm"; };
      packages.${system} = trees "base" // pkgs.lib.mapAttrs' (name: value:
        pkgs.lib.nameValuePair "${name}-change" value
      ) (trees "change") // {
        pnpm-peers = fixture "peers" "pnpm";
        inherit tools node clot cli;
        acquire = pkgs.runCommand "clot-acquire" { meta.mainProgram = "clot-acquire"; } ''
          mkdir -p "$out/bin"
          echo '#!${pkgs.python3}/bin/python3 -I' > "$out/bin/clot-acquire"
          cat ${./tools/acquire.py} >> "$out/bin/clot-acquire"
          chmod 0555 "$out/bin/clot-acquire"
        '';
        default = clot;
        import-npm-lock = import ./tests/import-npm-lock.nix { inherit pkgs node; };
        references = pkgs.buildEnv {
          name = "clot-references";
          paths = [ node pkgs.pnpm pkgs.bun pkgs.python3 ];
          pathsToLink = [ "/bin" ];
        };
      };
    };
}
