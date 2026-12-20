"""The simulated power of firmware stimuli on the gates of the Baochip-1x: how often every cell output of
the taped-out netlist toggles in every clock cycle.

    from experiment import build, find_toolchain
    from power import capture, disassembly

    find_toolchain()
    firmware = build(experiment, n_nops, settle_nops, out)      # an experiment of one instruction sequence
    counts = capture(firmware, stimuli, first, last, out / 'batch-0000')
    traces = counts.sum(1)                                      # (stimulus, cycle): all the cells together

`capture` runs a batch of firmware stimuli on the netlist core (experiment.simulate), whose model counts
the toggles of each cell output alone in each clock cycle around the instruction sequence (toggles.cpp),
and takes those of each stimulus's run of the sequence. The cycles of a run are those in which the execute
stage holds an instruction of the sequence (in_execute, sequence_runs), from the instruction at `first` to
the one at `last`: `disassembly` gives the addresses of a firmware's labels. `place` says where a cell
output is: the register, RAM or module.

What the counts are not: the simulation has no delays, so no glitch is counted, and every cell weighs the
same, whatever it drives.
"""
import os
import re

import numpy as np

from experiment import simulate, warm_up

# A model built for one thread simulates a batch in 4.5 s against 3 s for one built for five, on a third of
# the CPU time (50 stimuli, measured): a batch per core, then.
os.environ.setdefault('VEXSIM_THREADS', '1')
NETLIST = ['TOP', 'sim', 'cram_axi', 'u_netlist']


def in_execute(batch):
    """The address of the instruction in the execute stage in each clock cycle of a batch's simulation, -1
    where the stage holds none, and in the cycles the model counted no toggles in (cycles.txt)."""
    cycles = np.loadtxt(batch / 'cycles.txt', np.int64, ndmin=2).reshape(-1, 3)
    addresses = np.full(cycles[:, 0].max(initial=-1) + 2, -1)
    addresses[cycles[:, 0]] = cycles[:, 1]
    return addresses


def sequence_runs(addresses, first, last):
    """The cycles of each run of the instruction sequence in a simulation, warm-up included: (its first, how many),
    from the first cycle its instruction at `first` is in the execute stage to the last cycle the one at `last` is.

    The trigger does not say them. The store that raises it goes out over the AXI bus while the core runs
    on, and `report` changes 13 to 17 cycles after the store was in the execute stage: by then a short
    sequence is over.
    """
    starts = np.flatnonzero((addresses == first) & (np.roll(addresses, 1) != first))
    ends = np.flatnonzero((addresses == last) & (np.roll(addresses, -1) != last))
    return [(int(start), int(end - start + 1)) for start, end in zip(starts, ends, strict=True)]


def per_pin(batch, runs, offsets):
    """The toggles of each cell output alone in the cycles `offsets` of the runs of the instruction sequence
    (sequence_runs), as the model of a batch's simulation counted them: (run, pin, offset), the pins in the
    order of pins.txt.

    Raises SystemExit when the model did not count both time steps of each of these cycles: they are out of
    its window (experiment.simulate).
    """
    cycles = np.loadtxt(batch / 'cycles.txt', np.int64, ndmin=2).reshape(-1, 3)
    toggles = np.fromfile(batch / 'toggles.bin', np.uint8).reshape(len(cycles), -1)
    row = {cycle: at for at, (cycle, _, steps) in enumerate(cycles.tolist()) if steps == 2}
    wanted = [first + offset for first, _ in runs for offset in offsets]
    if not row.keys() >= set(wanted):
        raise SystemExit(f'the model counted both time steps of {len(row.keys() & set(wanted))} of the '
                         f'{len(set(wanted))} cycles to count: its window is not around the instruction sequence')
    return np.ascontiguousarray(toggles[[row[cycle] for cycle in wanted]]
                                .reshape(len(runs), len(offsets), -1).transpose(0, 2, 1))


def capture(firmware, stimuli, first, last, out):
    """Simulate a batch of firmware stimuli on the netlist core, in the directory `out`, and count the
    toggles of each cell output alone in each clock cycle of each stimulus's run of the instruction
    sequence: (stimulus, cell output, cycle). Summed over the cell outputs, it is a stimulus's power trace.

    firmware: the SocFirmware of experiment.build, of an experiment of one instruction sequence. stimuli:
    those of the batch, in the order the firmware runs them. first, last: the addresses of the sequence's
    first and last instruction (sequence_runs). `out` gets what experiment.simulate leaves, but for
    toggles.bin: pins.txt names the cell outputs in the order of the counts, a line each.

    Raises SystemExit, with the directory, when the simulation fails or a reply is wrong
    (experiment.simulate), when the sequence did not run once per stimulus in the same number of cycles,
    and when the model did not count a cycle of it (per_pin).
    """
    simulate(firmware, stimuli, True, out, toggles=(first, last))
    runs = sequence_runs(in_execute(out), first, last)[len(warm_up(firmware.experiment)):]
    lengths = sorted({cycles for _, cycles in runs})
    if len(runs) != len(stimuli) or len(lengths) > 1:
        raise SystemExit(f'{out}: the instruction sequence ran {len(runs)} times for {len(stimuli)} stimuli, in '
                         f'{lengths} cycles: its timing depends on its inputs')
    try:
        counts = per_pin(out, runs, range(lengths[0]))
    except SystemExit as error:
        raise SystemExit(f'{out}: {error}') from None
    (out / 'toggles.bin').unlink()            # tens of MB, all of them in `counts`
    return counts


def place(pin):
    """Where a cell output is, from its name in pins.txt: the register it is a bit of, the RAM it is the
    output of, or else the logic of its module."""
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
