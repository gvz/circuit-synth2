{
  description = "circuit-synth development shell: Python, uv, KiCad and its libraries";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs = { self, nixpkgs }:
    let
      systems = [ "x86_64-linux" "aarch64-linux" "x86_64-darwin" "aarch64-darwin" ];
      forAllSystems = f: nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});
    in
    {
      devShells = forAllSystems (pkgs:
        let
          python = pkgs.python313;
          kicad = pkgs.kicad;
          libs = kicad.libraries;

          # Runtime libraries that PyPI wheels (numpy, scipy, lxml, ...) link against.
          wheelLibs = with pkgs; [
            stdenv.cc.cc.lib
            zlib
            libxml2
            libxslt
          ];
        in
        {
          default = pkgs.mkShell {
            packages = [
              python
              pkgs.uv
              pkgs.git
              pkgs.git-lfs
              pkgs.gnumake
              pkgs.pkg-config
              pkgs.gcc
              kicad
            ];

            env = {
              # Let uv use this interpreter instead of downloading its own.
              UV_PYTHON = "${python}/bin/python";
              UV_PYTHON_DOWNLOADS = "never";
              KICAD_SYMBOL_DIR = "${libs.symbols}/share/kicad/symbols";
              KICAD_FOOTPRINT_DIR = "${libs.footprints}/share/kicad/footprints";
              KICAD_3DMODEL_DIR = "${libs.packages3d}/share/kicad/3dmodels";
              KICAD_TEMPLATE_DIR = "${libs.templates}/share/kicad/template";
            };

            shellHook = ''
              export LD_LIBRARY_PATH="${pkgs.lib.makeLibraryPath wheelLibs}''${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
              if [ ! -d .venv ]; then
                echo "No .venv yet. Create it with: uv sync --extra dev --extra test"
              fi
              [ -f .venv/bin/activate ] && . .venv/bin/activate
            '';
          };
        });
    };
}
