{
  description = "Power simulation of the Baochip-1x netlist: the toggles of every cell output while firmware runs";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs = { self, nixpkgs }:
    let
      # The prebuilt model is an x86-64 Linux program.
      pkgs = nixpkgs.legacyPackages.x86_64-linux;

      # The model of a release (ci/bundle.sh): a new one changes this and action.yml's default together.
      model = pkgs.fetchurl {
        url = "https://github.com/hegzploit/baochip-power-sim/releases/download/simulator-2/baochip-netlist-sim.tar.zst";
        hash = "sha256-ucu/i9xu9o30XcsdbQsbW9XyeLGYCi0cNvmUAn972ag=";
      };

      # This directory with the model unpacked in it, as the action has it, in share/baochip-power-sim.
      simulator = pkgs.stdenv.mkDerivation {
        name = "baochip-power-sim";
        src = self;
        nativeBuildInputs = [ pkgs.autoPatchelfHook pkgs.makeWrapper pkgs.zstd ];
        # What the model loads, besides the libevent and json-c that it brings in sim-libs/.
        buildInputs = [ pkgs.stdenv.cc.cc.lib pkgs.zlib pkgs.lz4 ];
        installPhase = ''
          mkdir -p $out/share $out/bin
          cp -r . $out/share/baochip-power-sim
          cd $out/share/baochip-power-sim
          zstd -dc ${model} | tar -x
          substituteInPlace vexsim-native --replace-fail /usr/bin/time ${pkgs.time}/bin/time
          # The release has the model built for one thread. A run works outside the store, which is read-only.
          wrapProgram $PWD/vexsim-native --set-default VEXSIM_THREADS 1 \
            --run 'export VEXSIM_RUNS=''${VEXSIM_RUNS:-''${TMPDIR:-/tmp}}' \
            --prefix PATH : ${pkgs.lib.makeBinPath (with pkgs; [ coreutils findutils gnugrep util-linux python3 ])}
          ln -s $PWD/vexsim-native $out/bin/vexsim-native
        '';
        meta.mainProgram = "vexsim-native";
      };

      python = pkgs.python3.withPackages (ps: [ ps.numpy ]);
      # The harness's assembler, riscv32-none-elf-gcc and its binutils, as in the flow's shell.
      assembler = pkgs.pkgsCross.riscv32-embedded.buildPackages.gcc;
    in
    {
      packages.x86_64-linux.default = simulator;

      # What experiment.py and power.py need, and vexsim-native. A project's flake takes it with
      # inputsFrom = [ baochip-power-sim.devShells.x86_64-linux.default ] in a shell of its own.
      devShells.x86_64-linux.default = pkgs.mkShell {
        packages = [ simulator python assembler ];
        # In shellHook, so that a shell with inputsFrom has them too.
        shellHook = ''
          export BAOCHIP_POWER_SIM=${simulator}/share/baochip-power-sim
          export PYTHONPATH=$BAOCHIP_POWER_SIM''${PYTHONPATH:+:$PYTHONPATH}
        '';
      };

      # The README's example on two stimuli, with the model and the tools of this flake: nix flake check.
      checks.x86_64-linux.default = pkgs.runCommand "baochip-power-sim-check" {
        nativeBuildInputs = [ simulator python assembler ];
      } ''
        PYTHONPATH=${simulator}/share/baochip-power-sim python3 - <<'EOF'
        from pathlib import Path
        from experiment import build
        from power import capture, disassembly
        from pre_silicon_flow.firmware.experiment import EXPERIMENTS

        experiment = EXPERIMENTS['xor']
        firmware = build(experiment, 1, 0, Path('out'))
        instructions, labels = disassembly(firmware.dis)
        first = labels['sequence_xor']
        last = min(address for address, text in instructions.items() if address > first and text == 'ret')
        counts = capture(firmware, experiment.draw_firmware_stimuli(2), first, last, Path('out/batch-0000'))
        assert counts.shape[:2] == (2, 59144) and counts.sum() > 0, counts.shape
        print(counts.shape, counts.sum())
        EOF
        touch $out
      '';
    };
}
