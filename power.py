"""The simulated power of firmware stimuli on the gates of the Baochip-1x: how often every cell output of
the taped-out netlist toggles in every clock cycle.

    from experiment import build, find_toolchain
    from power import capture, disassembly

    find_toolchain()
    firmware = build(experiment, n_nops, settle_nops, out)      # an experiment of one instruction sequence
    counts = capture(firmware, stimuli, first, last, out / 'batch-0000')
    traces = counts.sum(1)                                      # (stimulus, cycle): all the cells together

`capture` runs a batch of firmware stimuli on the netlist core (experiment.simulate) and counts, from the
dump, the toggles of each cell output alone in each clock cycle of each stimulus's run of the instruction
sequence. The cycles of a run are those in which the execute stage holds an instruction of the sequence
(in_execute, sequence_runs), from the instruction at `first` to the one at `last`: `disassembly` gives the
addresses of a firmware's labels. `place` says where a cell output is: the register, RAM or module.

ntofu, where installed, counts the toggles of all cells a second time, and a batch whose two counts differ
fails.

What the counts are not: the simulation has no delays, so no glitch is counted, and every cell weighs the
same, whatever it drives.
"""
import glob
import json
import os
import re
import shutil
import subprocess

import numpy as np
from pywellen import Waveform

from experiment import simulate, warm_up

# A model built for one thread simulates a batch as fast as one built for five, on a third of the CPU time
# (34 s for 50 stimuli, measured): a batch per core, then.
os.environ.setdefault('VEXSIM_THREADS', '1')
CYCLE = 1250              # ps: the simulation's clock period
NETLIST = ['TOP', 'sim', 'cram_axi', 'u_netlist']


def find_ntofu():
    """ntofu, from PATH or else the Nix store; None where there is none, as on a CI runner: the toggles of
    all cells are then the sum of those counted per cell output, which every batch so far has found equal."""
    return shutil.which('ntofu') or next(iter(sorted(glob.glob('/nix/store/*-ntofu-*/bin/ntofu'))[-1:]), None)


def scope(wave, path):
    found = None
    for name in path:
        found = next(child for child in (wave.scopes() if found is None else found.scopes()) if child.name == name)
    return found


def output_pins(wave):
    """The output pins of the leaf cells below the netlist, one per physical net: (ntofu's name of it, its Var)."""
    pins = []

    def walk(cell, path):
        path = path + [f'module {cell.name}']
        children = cell.scopes()
        for child in children:
            walk(child, path)
        if not children:
            for var in cell.vars():
                if var.direction == 'Output':
                    reference = var.name if var.bitwidth == 1 else f'{var.name} [{var.bitwidth - 1}:0]'
                    pins.append(('->'.join(path + [reference]), var))
    walk(scope(wave, NETLIST), [f'module {name}' for name in NETLIST[:-1]])
    return pins


def in_execute(wave):
    """The address of the instruction in the execute stage in each clock cycle of a dump, -1 where the stage
    holds none."""
    cpu = scope(wave, NETLIST + ['VexRiscvAxi4'])

    def changes(name):
        times, values = zip(*next(var for var in cpu.vars() if var.name == name).signal)
        return np.array(times), np.array(values, np.int64)
    times, addresses = changes('execute_PC')
    at = np.arange(times[-1] // CYCLE + 1) * CYCLE
    valid_times, valid = changes('execute_arbitration_isValid')
    return np.where(valid[np.searchsorted(valid_times, at, side='right') - 1] == 1,
                    addresses[np.searchsorted(times, at, side='right') - 1], -1)


def sequence_runs(addresses, first, last):
    """The cycles of each run of the instruction sequence in a dump, warm-up included: (its first, how many),
    from the first cycle its instruction at `first` is in the execute stage to the last cycle the one at `last` is.

    The trigger does not say them. The store that raises it goes out over the AXI bus while the core runs
    on, and `report` changes 13 to 17 cycles after the store was in the execute stage: by then a short
    sequence is over.
    """
    starts = np.flatnonzero((addresses == first) & (np.roll(addresses, 1) != first))
    ends = np.flatnonzero((addresses == last) & (np.roll(addresses, -1) != last))
    return [(int(start), int(end - start + 1)) for start, end in zip(starts, ends, strict=True)]


def count_toggles(ntofu, batch, pins_file):
    """The toggles of all the cell outputs of pins_file per clock cycle of a batch's dump, by ntofu. Sample k
    is of cycle k + 1: `per_pin` counts the same from the dump itself, and `capture` compares the two."""
    (batch / 'ntofu.json').write_text(json.dumps({
        'vcdGlob': 'sim.fst', 'signalsFileNameLiterals': os.path.relpath(pins_file, batch),
        'leakageModel': 'HammingDistance', 'valueExtractFunction': 'valueExtractIndex', 'writeTraces': True,
        'traceFileName': 'toggles.h5', 'align': True, 'downsample': CYCLE, 'window': False, 'windowFrom': None,
        'windowTo': None}))
    subprocess.run([ntofu, '-s', batch / 'ntofu.json', '-l', 'warning'], check=True, capture_output=True)
    import h5py                       # ntofu's output alone needs it
    with h5py.File(batch / 'toggles.h5') as file:
        samples = np.asarray(file['leakages'][0])
    (batch / 'toggles.h5').unlink()
    return samples


def per_pin(wave, pins, runs, offsets):
    """The toggles of each cell output alone in the cycles `offsets` of the runs of the instruction sequence
    in a dump (sequence_runs): (run, pin, offset), the pins as output_pins lists them."""
    counts = np.zeros((len(runs), len(pins), len(offsets)), np.uint8)
    column = {first + offset: (run, at) for run, (first, _) in enumerate(runs) for at, offset in enumerate(offsets)}
    # The tie cells' outputs share a signal, and it never changes. A SignalId has no equality and no number
    # but in its text, SignalId(84753).
    one_bit = {str(var.signal_ref): at for at, (_, var) in enumerate(pins) if var.bitwidth == 1}

    def step(time, values, changed):
        to = column.get(time // CYCLE)
        if to is not None:
            np.add.at(counts[to[0], :, to[1]], [one_bit[str(signal)] for signal in changed], 1)
    wave.stream_time_steps(step, [var for _, var in pins if var.bitwidth == 1])
    for at, (_, var) in enumerate(pins):
        if var.bitwidth > 1:          # a RAM's output: the bits that flip, as ntofu counts them
            changes = list(var.signal)
            for (_, before), (time, after) in zip(changes, changes[1:]):
                to = column.get(time // CYCLE)
                if to is not None:
                    counts[to[0], at, to[1]] += bin(int(before) ^ int(after)).count('1')
    return counts


def capture(firmware, stimuli, first, last, out):
    """Simulate a batch of firmware stimuli on the netlist core, in the directory `out`, and count the
    toggles of each cell output alone in each clock cycle of each stimulus's run of the instruction
    sequence: (stimulus, cell output, cycle). Summed over the cell outputs, it is a stimulus's power trace.

    firmware: the SocFirmware of experiment.build, of an experiment of one instruction sequence. stimuli:
    those of the batch, in the order the firmware runs them. first, last: the addresses of the sequence's
    first and last instruction (sequence_runs). `out` gets what experiment.simulate leaves, with the dump,
    and pins.txt: the cell outputs in the order of the counts, a line each, as ntofu names them.

    Raises SystemExit, with the directory, when the simulation fails or a reply is wrong
    (experiment.simulate), when the sequence did not run once per stimulus in the same number of cycles,
    and when ntofu counts otherwise.
    """
    simulate(firmware, stimuli, True, out)
    wave = Waveform(str(out / 'sim.fst'))
    pins = output_pins(wave)
    (out / 'pins.txt').write_text(''.join(f'"{name}"\n' for name, _ in pins))
    runs = sequence_runs(in_execute(wave), first, last)[len(warm_up(firmware.experiment)):]
    lengths = sorted({cycles for _, cycles in runs})
    if len(runs) != len(stimuli) or len(lengths) > 1:
        raise SystemExit(f'{out}: the instruction sequence ran {len(runs)} times for {len(stimuli)} stimuli, in '
                         f'{lengths} cycles: its timing depends on its inputs')
    counts = per_pin(wave, pins, runs, range(lengths[0]))
    ntofu = find_ntofu()
    if ntofu:
        samples = count_toggles(ntofu, out, out / 'pins.txt')         # its sample k is of cycle k + 1
        if (counts.sum(1) != np.stack([samples[cycle - 1:cycle - 1 + cycles] for cycle, cycles in runs])).any():
            raise SystemExit(f'{out}: the toggles counted per cell output do not add up to those of ntofu')
    return counts


def place(pin):
    """Where a cell output is, from ntofu's name of it: the register it is a bit of, the RAM it is the output
    of, or else the logic of its module."""
    *modules, cell, name = [part.removeprefix('module ') for part in pin.split('->')[len(NETLIST):]]
    for at, part in enumerate([*modules, cell]):
        # decode_to_execute_RS2_reg_12_, and of an array RegFilePlugin_regFile_reg_9__9_6_ (word 9, bits 9 to 6)
        register = re.fullmatch(r'(.+?)_reg(?:_(\d+)_(?=_))?[\d_]*', part)
        if register:
            word = f'[{register[2]}]' if register[2] else ''
            return 'register ' + '.'.join([*modules[:at], register[1]]) + word
    if name.startswith('qa'):
        return 'RAM ' + '.'.join(modules)
    return 'logic of ' + ('.'.join(modules) or 'the top level')


def disassembly(path):
    """Of a fw.dis: {address: the instruction there}, and {label: its address}. An instruction is without
    what objdump adds after a `#`: its guess of the address a load or a store is of, wrong for the stack's."""
    instructions, labels = {}, {}
    for line in path.read_text().splitlines():
        if match := re.match(r'\s*([0-9a-f]+):\s+[0-9a-f]+\s+(.*)', line):
            instructions[int(match[1], 16)] = ' '.join(match[2].split('#')[0].split())
        elif match := re.match(r'([0-9a-f]+) <(\w+)>:', line):
            labels[match[2]] = int(match[1], 16)
    return instructions, labels
