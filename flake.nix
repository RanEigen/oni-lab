{
  description = "ONI simulation research environment with Codex CLI";

  inputs.nixpkgs.url = "flake:nixpkgs";

  outputs = { nixpkgs, ... }:
    let
      system = "x86_64-linux";
      pkgs = nixpkgs.legacyPackages.${system};
    in
    {
      packages.${system}.default = pkgs.codex;

      checks.${system}.rust-cell-replay = pkgs.runCommand "rust-cell-replay" {
        nativeBuildInputs = [ pkgs.rustc pkgs.python3 ];
      } ''
        rustc --crate-name cell_serial --edition=2021 -O ${./cell_serial.rs} -o cell-serial
        ONI_SERIAL="$PWD/cell-serial" PYTHONPATH=${./.} python3 -m unittest -v test_serial_bits
        python3 ${./.}/cell_pack.py compare ${./examples/grid-events-v1.zip} --save-tool "$PWD/cell-serial" > "$out"
      '';

      devShells.${system}.default = pkgs.mkShell {
        packages = with pkgs; [ codex cmake python3 mono binutils rustc ];
        buildInputs = [ pkgs.zlib ];
      };
    };
}
