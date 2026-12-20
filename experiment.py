#!/usr/bin/env python3
"""Run an experiment of pre-silicon-flow on the Baochip-1x as vex-sim simulates it, and check its replies.

    ./experiment.py rtype --count 2000             # the RTL core
    ./experiment.py rtype --count 2000 --netlist   # the taped-out gate-level netlist

It builds the experiment's firmware for the Baochip platform (firmware/baochip.S) from the flow's own
harness and experiment, and runs the flow's firmware stimuli (stimulus i is the one every capture backend
of the flow runs) in batches: a batch is one simulation with ./vexsim-native, of a boot image that holds
the firmware and the batch's stimuli. Every reply is compared with what the flow's instruction models
expect. In out/EXPERIMENT/{rtl,netlist}/: fw.elf and fw.dis, and per batch, in batch-NNNN/, boot.bin,
console.log and sim.fst.

A batch runs warm-up stimuli before its own, one per instruction sequence (warm_up): its first triggers
and replies are theirs, and whatever reads a batch's windows skips them.

The harness and the experiments are pre-silicon-flow's, imported from FLOW: the copy in flow/ of what is
used of them, or the checkout that PRE_SILICON_FLOW names.
"""
import argparse
import glob
import os
import re
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

HERE = Path(__file__).resolve().parent
FLOW = Path(os.environ.get('PRE_SILICON_FLOW') or HERE / 'flow')
sys.path.insert(0, str(FLOW / 'src'))
from pre_silicon_flow.firmware import ASSEMBLY, CROSS, TRIGGER_HIGH, TRIGGER_LOW, load_for_soc, render  # noqa: E402
from pre_silicon_flow.firmware.experiment import EXPERIMENTS  # noqa: E402

# What this VexRiscv runs of the flow's instructions: no Zba, Zbb, Zbs or Zbkb, so an experiment that
# needs them (bitmanip, random-sequence) fails to assemble, not at run time. No `c`, as in the flow.
# Zkne and Zknd are the AES instructions of its AesZknPlugin (GenCramSoC.scala).
MARCH = 'rv32im_zicsr_zkne_zknd'
# What baochip.S writes to the testbench's CSR `report`, which the simulation's console shows:
START = 1 << 28           # first, once; also the mark of a word's high half
TRIGGER = 0x800           # an instruction sequence's trigger-high store
TRAP = 0xE                # the top nibble of what its trap handler writes


def find_toolchain():
    """Put the riscv32-none-elf- toolchain on PATH: the one of the flow's `nix develop`, from the Nix
    store, unless PATH has one already."""
    if shutil.which(CROSS + 'gcc'):
        return
    found = sorted(glob.glob(f'/nix/store/*-{CROSS}gcc-wrapper-*/bin'))
    if not found:
        raise SystemExit(f"no {CROSS}gcc on PATH or in the Nix store; run inside the flow's `nix develop`")
    os.environ['PATH'] = found[-1] + os.pathsep + os.environ['PATH']


def commented(source, experiment):
    """The flow's rendering of an experiment (experiment.S) with a comment on each of its parts, for whoever
    reads the file in out/. Only comments are added: what is assembled stays the same."""
    above = (('.equ NWORDS', 'How many words a stimulus has: one for each register below.'),
             ('.equ SETTLE_NOPS', 'How many nops the harness runs between loading the registers and the sequence.'),
             ('.macro LOAD_REGISTERS', "Before the sequence, the harness loads the stimulus's words from the stack into "
                                       'the registers.'),
             ('.macro STORE_REGISTERS', 'After it, the harness stores the registers back, and replies with them.'),
             ('sequence_', "What runs under the trigger. The harness calls it with the trigger's address in t5 and its "
                           'mask in t6.'),
             ('.p2align', 'The sequences by index: the harness calls the one a stimulus names.'),
             ('.equ NSEQUENCES', 'How many sequences there are.'))
    beside = {TRIGGER_HIGH: 'raise the trigger',
              TRIGGER_LOW: "the trigger's second store; here the reply's first write lowers it (baochip.S)",
              'ret': 'back to the harness'}
    lines, raised = [], False
    for line in source.splitlines():
        text = line.strip()
        lines += [f'{line[:len(line) - len(line.lstrip())]}# {comment}' for start, comment in above if text.startswith(start)]
        if text.startswith('.rept'):          # the nops before the instructions, or those after them
            lines.append('    # Nops between ' + ('raising the trigger and the instructions.' if raised else
                                                  "the instructions and the trigger's second store."))
        lines.append(f'{line:<28}# {beside[text]}' if text in beside else line)
        raised = text == TRIGGER_HIGH
    origin = getattr(experiment, 'source', None)        # the file its instructions are from, if it names one
    lines.insert(1, '# The comments are from experiment.py'
                    + (f', the instructions under the trigger from {os.path.relpath(origin)}.' if origin else '.'))
    return '\n'.join(lines) + '\n'


def build(experiment, n_nops, settle_nops, out):
    """Build an experiment's firmware for the Baochip platform in the directory `out`, as the flow's
    build_for_soc does for its SoC: experiment.S (render), fw.elf, fw.bin, fw.dis.
    Returns the flow's SocFirmware of it: its memory_image is the boot image, its replies what to expect."""
    out.mkdir(parents=True, exist_ok=True)
    (out / 'experiment.S').write_text(commented(render(experiment, n_nops, settle_nops), experiment))
    elf = out / 'fw.elf'
    assembled = subprocess.run([CROSS + 'gcc', '-x', 'assembler', f'-march={MARCH}', '-mabi=ilp32', '-nostdlib',
                                '-nostartfiles', '-I', ASSEMBLY, '-I', out, '-Wl,--no-warn-rwx-segments',
                                '-T', HERE / 'firmware' / 'baochip.ld', HERE / 'firmware' / 'baochip.S', '-o', elf])
    if assembled.returncode:
        raise SystemExit(f'{experiment} does not assemble for this VexRiscv (-march={MARCH}); the assembler '
                         f'says why above')
    subprocess.run([CROSS + 'objcopy', '-O', 'binary', elf, out / 'fw.bin'], check=True)
    with open(out / 'fw.dis', 'w') as file:
        subprocess.run([CROSS + 'objdump', '-d', elf], check=True, stdout=file)
    return load_for_soc(experiment, out)


def reported(console):
    """What the firmware wrote to `report`, from the simulation's console output (baochip.S says how).
    Returns how often the trigger rose, and the words of the replies.

    Raises SystemExit when the firmware did not start, trapped, or the console holds half a word.
    """
    values = [int(value, 16) for value in re.findall(r'Report update: ([0-9a-f]{8})', console)]
    if values[:1] != [START]:
        raise SystemExit(f'the firmware did not start: the console\'s first "Report update" is not {START:08x}')
    halves = [(value >> 12) & 0xFFFF for value in values]
    for at, value in enumerate(values):
        if value >> 28 == TRAP:
            mepc = hex(halves[at + 2] << 16 | halves[at + 1]) if at + 2 < len(values) else 'unknown'
            raise SystemExit(f'the core trapped: mcause {halves[at]:#x}, mepc {mepc} (see fw.dis)')
    of_replies = [at for at, value in enumerate(values) if at > 0 and value != TRIGGER]
    low, high = of_replies[0::2], of_replies[1::2]
    if (len(low) != len(high) or any(values[at] & START for at in low)
            or not all(values[at] & START for at in high)):
        raise SystemExit('the console does not hold whole words: the run ended early')
    words = [halves[high_at] << 16 | halves[low_at] for low_at, high_at in zip(low, high)]
    return values.count(TRIGGER), np.array(words, '<u4')


def warm_up(experiment):
    """The firmware stimuli a batch runs before its own: one per instruction sequence, in their order,
    every input 0.

    This core fetches through an instruction cache, which a simulation starts with empty. The first time an
    instruction sequence runs, the 32-byte lines of it and of the harness after it are fetched: `report`
    shows its trigger for 10 cycles longer than on every later run. After the warm-up, every line is in
    the cache.
    """
    stimuli = np.zeros(len(experiment.sequence_names), experiment.firmware_stimulus_dtype)
    stimuli['instruction_sequence_index'] = np.arange(len(stimuli))
    return stimuli


def simulate(firmware, stimuli, netlist, out, toggles=None):
    """Simulate a batch of firmware stimuli in the directory `out`, after the warm-up stimuli, and check
    the replies of both.

    firmware: the SocFirmware of `build`. stimuli: those of the batch, in the order the firmware runs them.
    netlist: the gate-level netlist core, not the RTL. `out` gets boot.bin, vexsim.log, console.log and sim.fst.
    toggles: two addresses (first, last), for the netlist model to count the toggles of its cell outputs in
    the clock cycles in which its execute stage is at an instruction from the one before the first to the
    last, and dump nothing (vexsim-native --toggles): `out` gets toggles.bin, cycles.txt and pins.txt for
    sim.fst.

    Raises SystemExit, with the batch's directory, when the simulation fails, the trigger did not rise
    once per stimulus, or a reply differs from the instruction models.
    """
    out.mkdir(parents=True, exist_ok=True)
    stimuli = np.concatenate([warm_up(firmware.experiment), stimuli])
    image = out / 'boot.bin'
    image.write_bytes(firmware.memory_image(stimuli))
    try:
        with open(out / 'vexsim.log', 'w') as log:
            ran = subprocess.run([HERE / 'vexsim-native', *(['--netlist'] if netlist else []),
                                  *(['--toggles', '{:x},{:x}'.format(*toggles)] if toggles else []),
                                  '--bios', image, '--out', out, 'sim'], stdout=log, stderr=subprocess.STDOUT)
        if ran.returncode:
            raise SystemExit(f'vexsim-native failed with {ran.returncode} (see vexsim.log)')
        # What the flow's SoC would leave in memory, without its leading count: each stimulus's index, then
        # its registers after the instruction sequence, as words.
        expected = np.frombuffer(firmware.replies(stimuli)[4:], '<u4').reshape(len(stimuli), -1)
        triggers, reported_words = reported((out / 'console.log').read_text())
        if triggers != len(stimuli) or reported_words.size != expected.size:
            raise SystemExit(f'the trigger rose {triggers} times and {reported_words.size} words were reported; '
                             f'{len(stimuli)} stimuli of {expected.shape[1]} words were expected')
        reported_words = reported_words.reshape(expected.shape)
        wrong = np.flatnonzero((reported_words != expected).any(axis=1))
        if wrong.size:
            first = wrong[0]
            name = firmware.experiment.sequence_names[stimuli[first]['instruction_sequence_index']]
            raise SystemExit(f'{wrong.size} of {len(stimuli)} replies differ from the instruction models; the '
                             f'first, its stimulus {first} with the warm-up ({name}):\n'
                             f'  reported {[hex(word) for word in reported_words[first]]}\n'
                             f'  expected {[hex(word) for word in expected[first]]}')
    except SystemExit as error:
        raise SystemExit(f'{out}: {error}') from None


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('experiment', choices=sorted(EXPERIMENTS), help='the experiment of the flow to run')
    parser.add_argument('--count', type=int, default=200, help='how many firmware stimuli to run (default 200)')
    parser.add_argument('--netlist', action='store_true', help='simulate the gate-level netlist core, not the RTL')
    parser.add_argument('--n-nops', type=int, default=1,
                        help='the nops between each trigger edge and the instructions (default 1, the flow\'s)')
    parser.add_argument('--settle-nops', type=int, default=0,
                        help='the nops between loading the registers and the trigger (default 0, the flow\'s)')
    parser.add_argument('--batch-size', type=int, default=1000,
                        help='the firmware stimuli of one simulation (default 1000)')
    parser.add_argument('--jobs', type=int, default=max(1, os.cpu_count() * 8 // 10 // 5),
                        help='batches simulated side by side, each on the 5 threads a model is built for '
                             '(default: as many as 80 %% of the cores hold)')
    args = parser.parse_args()

    find_toolchain()
    experiment = EXPERIMENTS[args.experiment]
    out = HERE / 'out' / args.experiment / ('netlist' if args.netlist else 'rtl')
    firmware = build(experiment, args.n_nops, args.settle_nops, out)
    stimuli = experiment.draw_firmware_stimuli(args.count)
    batches = [stimuli[at:at + args.batch_size] for at in range(0, len(stimuli), args.batch_size)]

    started = time.monotonic()
    with ThreadPoolExecutor(args.jobs) as pool:
        running = [pool.submit(simulate, firmware, batch, args.netlist, out / f'batch-{index:04d}')
                   for index, batch in enumerate(batches)]
        for batch in running:
            batch.result()
    seconds = time.monotonic() - started
    print(f'{args.experiment} on the {"netlist" if args.netlist else "RTL"} core: {len(stimuli)} of {len(stimuli)} '
          f'replies match the instruction models, in {len(batches)} batch{"es" * (len(batches) > 1)} and {seconds:.0f} s '
          f'({len(stimuli) / seconds:.0f} stimuli a second)')


if __name__ == '__main__':
    main()
