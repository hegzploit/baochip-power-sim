#!/usr/bin/env python3
"""Check that the toggles the netlist model counts (vexsim-native --toggles: toggles.cpp, pins.py) are
those of its dump, of every cell output in every cycle it counted.

    venv/bin/python tests/toggles/check.py

It runs a batch of two stimuli of the experiment xor twice, dumping every cycle and counting, and counts
the dump's toggles with pywellen.
"""
import sys
import tempfile
from pathlib import Path

import numpy as np
from pywellen import Waveform

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from experiment import EXPERIMENTS, build, find_toolchain, simulate  # noqa: E402
from power import NETLIST, disassembly  # noqa: E402

CYCLE = 1250                  # ps: the clock period, two time steps


def dumped(dump, names, cycles):
    """The toggles of the cell outputs `names` (pins.txt) in each of the clock cycles `cycles` of a dump."""
    wave = Waveform(str(dump))
    pins = {}

    def walk(scope, path):
        for inner in scope.scopes():
            walk(inner, path + [f'module {inner.name}'])
        for var in scope.vars():
            pins['->'.join(path + [var.name if var.bitwidth == 1 else f'{var.name} [{var.bitwidth - 1}:0]'])] = var
    netlist = wave
    for name in NETLIST:
        netlist = next(scope for scope in netlist.scopes() if scope.name == name)
    walk(netlist, [f'module {name}' for name in NETLIST])
    variables = [pins[name] for name in names]
    counts = {cycle: np.zeros(len(names), np.uint8) for cycle in cycles}
    one_bit = {str(var.signal_ref): at for at, var in enumerate(variables) if var.bitwidth == 1}

    def step(time, values, changed):
        if time // CYCLE in counts:
            np.add.at(counts[time // CYCLE], [one_bit[signal] for signal in map(str, changed) if signal in one_bit], 1)
    wave.stream_time_steps(step, [var for var in variables if var.bitwidth == 1])
    for at, var in enumerate(variables):
        if var.bitwidth > 1:                    # a RAM's output: the bits that flip
            changes = list(var.signal)
            for (_, before), (time, after) in zip(changes, changes[1:]):
                if time // CYCLE in counts:
                    counts[time // CYCLE][at] += bin(int(before) ^ int(after)).count('1')
    return counts


def main():
    find_toolchain()
    with tempfile.TemporaryDirectory() as directory:
        out = Path(directory)
        experiment = EXPERIMENTS['xor']
        firmware = build(experiment, 1, 0, out)
        stimuli = experiment.draw_firmware_stimuli(2)
        instructions, labels = disassembly(firmware.dis)
        first = labels['sequence_xor']
        last = min(address for address, text in instructions.items() if address > first and text == 'ret')
        simulate(firmware, stimuli, True, out / 'counted', toggles=(first, last))
        simulate(firmware, stimuli, True, out / 'dumped')
        cycles = np.loadtxt(out / 'counted' / 'cycles.txt', np.int64, ndmin=2)
        toggles = np.fromfile(out / 'counted' / 'toggles.bin', np.uint8).reshape(len(cycles), -1)
        counted = [(cycle, row) for (cycle, _, steps), row in zip(cycles.tolist(), toggles) if steps == 2]
        names = (out / 'counted' / 'pins.txt').read_text().splitlines()
        counts = dumped(out / 'dumped' / 'sim.fst', names, [cycle for cycle, _ in counted])
        wrong = [cycle for cycle, row in counted if (row != counts[cycle]).any()]
        print(f'{len(counted)} cycles counted in both steps, of {len(names)} cell outputs; '
              f'{sum(int(row.sum()) for _, row in counted)} toggles')
        if not counted or wrong:
            raise SystemExit(f'the counts differ from the dump\'s in {len(wrong)} cycles, {wrong[:5]} first')
    print('ok')


if __name__ == '__main__':
    main()
