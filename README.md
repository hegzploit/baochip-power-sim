# Power simulation of the Baochip-1x netlist

How much of the Baochip-1x CPU switches while it runs a piece of code? This runs firmware on the taped-out
gate-level netlist of the CPU ([baochip/vex-sim](https://github.com/baochip/vex-sim), branch `netlist`) in
Verilator and counts the toggles of each of its 59,144 cell outputs in every clock cycle: the simulated
power, cell by cell and all together.

## In Python

```python
import sys
from pathlib import Path

sys.path.insert(0, 'baochip-power-sim')                 # this directory
from experiment import build, find_toolchain
from power import capture, disassembly
from pre_silicon_flow.firmware.experiment import EXPERIMENTS

out = Path('out')
find_toolchain()                                        # riscv32-none-elf-gcc on PATH
experiment = EXPERIMENTS['xor']                         # one instruction sequence: three xors
firmware = build(experiment, 1, 0, out)                 # a nop on either side of them
stimuli = experiment.draw_firmware_stimuli(50)
instructions, labels = disassembly(firmware.dis)
first = labels['sequence_xor']                          # where the sequence raises the trigger
last = min(address for address, text in instructions.items() if address > first and text == 'ret')
counts = capture(firmware, stimuli, first, last, out / 'batch-0000')
traces = counts.sum(1)                                  # (stimulus, cycle): all the cells together
```

`counts` is (stimulus, cell output, cycle): 50 x 59,144 x 8 here, the cycles being those in which the
execute stage holds the instructions from `first` to `last`. `out/batch-0000/pins.txt` names the cell
outputs in that order, and `power.place` says of a name which register, RAM or module it is in. Every
stimulus's reply is checked against the instruction models before anything is counted. A batch of 50
stimuli takes about a minute on one core.

An experiment is what the harness of the pre-silicon-flow project runs (`flow/`): instruction sequences
between two trigger stores, and the registers a stimulus loads before them. `experiment.py` builds its
firmware for the Baochip (`firmware/baochip.S`) and runs stimuli in batches; `power.py` counts.

## From the command line

    ./experiment.py rtype --count 2000 --netlist      # an experiment's stimuli, every reply checked; no counts
    ./vexsim-native --netlist --bios boot.bin --out out/mine sim       # any boot image: console.log and sim.fst
    python3 tests/test_power.py                       # the parts that need no simulation

Without `--netlist` both run the RTL core.

## What it needs

- A Python with numpy and pywellen 0.25.7.
- The assembler under the harness's names, `riscv32-none-elf-gcc` and the binutils. On Ubuntu they are in
  `gcc-riscv64-unknown-elf` under another name: `action.yml` links them.
- The compiled model of the netlist. Prebuilt for x86-64 Linux, built for one thread, from this
  repository's release:

      # at the top of this repository
      curl -L https://github.com/hegzploit/baochip-power-sim/releases/download/simulator-1/baochip-netlist-sim.tar.zst | zstd -dc | tar -x

  From source, `VEXSIM_THREADS=1 ./vexsim-native --netlist build` builds it from a checkout of vex-sim's
  branch `netlist` in `vex-sim/`, with Verilator 5.050 (vex-sim pins 5.052) and vex-sim's LiteX in `venv/`
  (its `VERSIONS` says which): 84 core-minutes. `ci/bundle.sh` packs the result.

The model is built with Verilator's gate and dataflow optimizations off (`vexsim-native` says why): with
them a buffer's output is its input's signal, and a count over the dump misses almost half of the toggles.
`tests/cell-outputs/check.py` checks that on a small netlist.

## In a GitHub workflow

```yaml
- uses: hegzploit/baochip-power-sim@main
  id: simulator
- run: ${{ steps.simulator.outputs.python }} measure.py
  env:
    PYTHONPATH: ${{ steps.simulator.outputs.path }}
```

The action installs the assembler, makes a Python with numpy and pywellen, and unpacks the prebuilt model.

## What it cannot say

The simulation has no delays: no glitch is counted, and every cell weighs the same, whatever it drives.
The counts are of the netlist alone, the CPU with its caches: the memories and peripherals that the
testbench puts around it are not counted.

## Parts

- `power.py`: the counts, from a batch's dump. `experiment.py`: firmware for an experiment, and its
  stimuli in batches through the simulator.
- `vexsim-native`: builds vex-sim's Verilator model and runs a boot image on it, without their container.
  `patches/`: our change to their testbench. `bin/verilator`: our flags, to LiteX's build.
- `firmware/`: the Baochip as a platform of the harness. `flow/`: the harness, the experiments and the
  instruction models, from the pre-silicon-flow project.
- ntofu, where installed, counts the toggles of all cells a second time, as a check.
