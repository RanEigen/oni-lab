{
  description = "ONI simulation research environment with Codex CLI";

  inputs.nixpkgs.url = "flake:nixpkgs";

  outputs = { self, nixpkgs, ... }:
    let
      system = "x86_64-linux";
      installRevision = builtins.getEnv "ONI_BUILD_REVISION";
      revision = self.rev or (
        if builtins.match "[0-9a-f]{40}" installRevision != null
        then installRevision else "unversioned"
      );
      pkgs = nixpkgs.legacyPackages.${system};
    in
    {
      packages.${system} = {
        default = pkgs.codex;
        worker = pkgs.writeShellApplication {
          name = "oni-worker";
          runtimeInputs = with pkgs; [ python3 gh mono binutils stdenv.cc rustc codex ];
          text = ''
            export ONI_REVISION=${revision}
            exec python3 -I ${self.outPath}/automation/worker.py "$@"
          '';
        };
      };
      nixosModules.oni-lab = import ./automation/module.nix { inherit self; };

      checks.${system}.rust-cell-replay = pkgs.runCommand "rust-cell-replay" {
        nativeBuildInputs = [ pkgs.rustc pkgs.python3 ];
      } ''
        rustc --crate-name cell_serial --edition=2021 -O ${./cell_serial.rs} -o cell-serial
        ONI_SERIAL="$PWD/cell-serial" PYTHONPATH=${./.} python3 -m unittest -v test_serial_bits
        python3 ${./.}/cell_pack.py compare ${./examples/grid-events-v1.zip} --save-tool "$PWD/cell-serial" > "$out"
      '';

      devShells.${system}.default = pkgs.mkShell {
        packages = with pkgs; [ codex gh cmake python3 mono binutils rustc ];
        buildInputs = [ pkgs.zlib ];
      };
    };
}
