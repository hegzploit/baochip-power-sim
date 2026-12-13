"""The firmware stage: what the core runs, the same on every capture backend.

    instructions      the instruction types and their instances: Instruction, RType, XOR, ...
    experiment        the experiments there are, EXPERIMENTS, of two kinds: Experiment, a target between
                      two neighbours, and RandomSequence, a program drawn at random
    assembly/         what a firmware is assembled from, besides its experiment: harness.S, the harness,
                      the same on every platform, and the platforms: soc.S, SealedHazard3's SoC, which
                      every simulator runs, and rp2350.S, the RP2350, with its linker script
    build_for_soc, build_for_rp2350
                      an experiment's firmware for a platform, with the capture backend's nops, as a
                      Firmware. It gives what the harness reads for a firmware stimulus and its reply; a
                      SocFirmware also the memory image of a run and the replies it leaves in it
    load_for_soc      the SocFirmware of a directory build_for_soc built in

    uv run -m pre_silicon_flow.firmware rtype --platform soc --n-nops 1 --settle-nops 0
"""
import logging
import shutil
import subprocess
import zlib
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .experiment import Experiment, RandomSequence

log = logging.getLogger(__name__)

ASSEMBLY = Path(__file__).parent / 'assembly'
CROSS = 'riscv32-none-elf-'
# Without `c`, which the RP2350's Hazard3 has: compressed instructions on the RP2350 alone would make
# its instruction stream differ from the simulators'.
MARCH = 'rv32ima_zicsr_zifencei_zba_zbb_zbkb_zbs'
# The harness enters an instruction sequence with the trigger's address in t5 and its mask in t6. The
# address 8 above it lowers the trigger on the RP2350 (GPIO_OUT_CLR) and ignores the write on the SoC
# (STATUS).
TRIGGER_HIGH = 'sw   t6, 0(t5)'
TRIGGER_LOW = 'sw   t6, 8(t5)'
# The RP2350's UART0 runs off its 12 MHz clk_peri, and a PL011 divides its clock by 16 at least.
RP2350_MAX_UART_BAUD = 750_000


def render(experiment, n_nops, settle_nops):
    """An experiment as assembly, for the harness to include as experiment.S.

    experiment: an experiment of EXPERIMENTS. n_nops: the nops between each trigger edge and the
    instructions. settle_nops: the nops between loading the registers and raising the trigger. The nops are
    the capture backend's: silicon needs them, a simulation does not.
    Returns the source. It defines NWORDS, SETTLE_NOPS, the macros LOAD_REGISTERS and STORE_REGISTERS that
    move the words of a firmware stimulus between the stack and the experiment's registers, one instruction
    sequence per name of its sequence_names (sequence_<name>: trigger high, n_nops nops, its instructions,
    n_nops nops, trigger low, ret), their table `sequences` in that order, and NSEQUENCES.

    Raises ValueError for fewer than 0 nops.
    """
    if n_nops < 0 or settle_nops < 0:
        raise ValueError(f'n_nops is {n_nops} and settle_nops {settle_nops}; neither can be below 0')
    registers = experiment.registers
    load = ''.join(f'    lw   {register}, (\\off + {4 * word})(sp)\n' for word, register in enumerate(registers))
    store = ''.join(f'    sw   {register}, (\\off + {4 * word})(sp)\n' for word, register in enumerate(registers))
    nops = f'    .rept {n_nops}\n    nop\n    .endr\n'
    sequences = ''.join(
        f'sequence_{name}:\n    {TRIGGER_HIGH}\n{nops}'
        + ''.join(f'    {line}\n' for line in experiment.assembly(instruction_sequence_index))
        + f'{nops}    {TRIGGER_LOW}\n    ret\n\n'
        for instruction_sequence_index, name in enumerate(experiment.sequence_names))
    table = ''.join(f'    .word sequence_{name}\n' for name in experiment.sequence_names)
    return (f'# The experiment {experiment}, rendered by {__name__}.render. Edit the experiment, not this file.\n\n'
            f'.equ NWORDS, {len(registers)}\n'
            f'.equ SETTLE_NOPS, {settle_nops}\n\n'
            f'.macro LOAD_REGISTERS off\n{load}.endm\n\n'
            f'.macro STORE_REGISTERS off\n{store}.endm\n\n'
            f'{sequences}'
            f'.p2align 2\nsequences:\n{table}.equ NSEQUENCES, {len(experiment.sequence_names)}\n')


def window_disasm(disassembly, experiment):
    """Firmware.window_disasm of a firmware's disassembly file (fw.dis) and its experiment."""
    lines = Path(disassembly).read_text().splitlines()
    mnemonic, operands = TRIGGER_LOW.split(maxsplit=1)
    lowers_trigger = [mnemonic, operands.replace(' ', '')]
    windows = []
    for name in experiment.sequence_names:
        label = next((i for i, line in enumerate(lines) if line.endswith(f'<sequence_{name}>:')), None)
        if label is None:
            raise RuntimeError(f'{disassembly} has no sequence_{name}')
        end = next((i for i in range(label, len(lines)) if lines[i].split('\t')[2:4] == lowers_trigger), None)
        if end is None:
            raise RuntimeError(f'{disassembly}: sequence_{name} does not lower the trigger')
        windows.append('\n'.join(lines[label:end + 1]))
    return '\n\n'.join(windows) + '\n'


@dataclass(frozen=True)
class Firmware:
    """An experiment's firmware for a platform, as build_for_soc or build_for_rp2350 made it.

    experiment  the experiment, of EXPERIMENTS
    elf, dis    the linked firmware and its disassembly
    bin         the bytes the platform loads, from the firmware's first address. The same for every
                build of the same sources, which the ELF is not
    """
    experiment: Experiment | RandomSequence
    elf: Path
    bin: Path
    dis: Path

    def window_disasm(self):
        """What runs under the trigger, as the disassembly gives it: each instruction sequence from its
        label to the store that lowers the trigger, with addresses and encodings.

        Raises RuntimeError when the disassembly does not hold the experiment's instruction sequences.
        """
        return window_disasm(self.dis, self.experiment)

    def firmware_stimulus_bytes(self, firmware_stimulus):
        """What the harness reads for one firmware stimulus: its instruction_sequence_index, then its
        words little-endian.

        firmware_stimulus: one of the experiment's draw_firmware_stimuli.
        Raises ValueError for anything else, and for an instruction_sequence_index the experiment does
        not have: the harness would misread the words of another experiment, and run no instruction
        sequence for an unknown index.
        """
        firmware_stimulus = np.asarray(firmware_stimulus)
        one_stimulus = (firmware_stimulus.dtype == self.experiment.firmware_stimulus_dtype
                        and firmware_stimulus.shape == ())
        if not one_stimulus:
            raise ValueError(f'{self.experiment}: the harness reads one firmware stimulus of its '
                             f'draw_firmware_stimuli, not {firmware_stimulus.dtype} of shape '
                             f'{firmware_stimulus.shape}')
        instruction_sequence_index = int(firmware_stimulus['instruction_sequence_index'])
        if not 0 <= instruction_sequence_index < len(self.experiment.sequence_names):
            raise ValueError(f'{self.experiment}: instruction_sequence_index {instruction_sequence_index} '
                             f'is not one of 0..{len(self.experiment.sequence_names) - 1}')
        return bytes([instruction_sequence_index]) + firmware_stimulus['inputs'].tobytes()

    def reply_bytes(self, firmware_stimulus):
        """The reply the harness sends for one firmware stimulus over the RP2350's UART: its
        instruction_sequence_index, then the CRC-32 (zlib's) of what the registers hold after the instruction
        sequence, as words little-endian in the order of the stimulus's words (the experiment's
        registers_after), itself little-endian. rp2350.S says why a CRC.

        firmware_stimulus: as firmware_stimulus_bytes takes it, with the same errors.
        """
        index, words = self._registers_after(firmware_stimulus)
        return index + zlib.crc32(words).to_bytes(4, 'little')

    def _registers_after(self, firmware_stimulus):
        """A firmware stimulus's instruction_sequence_index as a byte, and what the registers hold after its
        instruction sequence, as words little-endian in the order of its words."""
        index = self.firmware_stimulus_bytes(firmware_stimulus)[:1]
        words = np.array(self.experiment.registers_after(np.asarray(firmware_stimulus)), '<u4').tobytes()
        return index, words


def _as_words(count, messages):
    """A count, then messages of the harness (an index byte, then words), as words: what the SoC's platform
    reads and writes, by words. The index becomes a word of its own."""
    return count.to_bytes(4, 'little') + b''.join(message[:1] + bytes(3) + message[1:] for message in messages)


@dataclass(frozen=True)
class SocFirmware(Firmware):
    """An experiment's firmware for SealedHazard3's SoC, as build_for_soc made it.

    base    the address of the firmware's first byte
    inputs  the address the SoC's platform reads its firmware stimuli from and writes their replies to
    """
    base: int
    inputs: int

    def memory_image(self, firmware_stimuli):
        """The SRAM contents for a run of firmware stimuli, from `base`: the firmware, zeros up to `inputs`,
        then how many stimuli there are, and each one's firmware_stimulus_bytes, all as words (the index
        becomes a word of its own).

        firmware_stimuli: some of the experiment's draw_firmware_stimuli, in the order the firmware is to run
        them. Raises ValueError for none, and what firmware_stimulus_bytes raises.
        """
        if len(firmware_stimuli) < 1:
            raise ValueError('a memory image holds at least one firmware stimulus')
        code = self.bin.read_bytes()
        return (code + bytes(self.inputs - self.base - len(code))
                + _as_words(len(firmware_stimuli), map(self.firmware_stimulus_bytes, firmware_stimuli)))

    def reply_bytes(self, firmware_stimulus):
        """The reply the harness writes for one firmware stimulus in the SoC's memory: its
        instruction_sequence_index, then what the registers hold after the instruction sequence, little-endian
        in the order of the stimulus's words (the experiment's registers_after).

        firmware_stimulus: as firmware_stimulus_bytes takes it, with the same errors.
        """
        index, words = self._registers_after(firmware_stimulus)
        return index + words

    def replies(self, firmware_stimuli):
        """What the SRAM holds from `inputs` once the firmware has run the firmware stimuli of a memory image:
        none left to run, then each one's reply_bytes in its place, as words."""
        return _as_words(0, map(self.reply_bytes, firmware_stimuli))


def _build(experiment, n_nops, settle_nops, out, source, linker_script, include, symbols):
    """Render an experiment with its nops and link it with a platform's assembly file.

    out: the directory to build in. It gets experiment.S (render), fw.elf, fw.bin and fw.dis.
    source: the platform's assembly file. linker_script: its linker script. include: the directories of
    what it includes besides harness.S and experiment.S. symbols: the assembler symbols it expects,
    name -> value.
    Returns (elf, bin, dis). Needs the riscv32-none-elf- toolchain on PATH.
    """
    out.mkdir(parents=True, exist_ok=True)
    (out / 'experiment.S').write_text(render(experiment, n_nops, settle_nops))
    elf, binary, disassembly = out / 'fw.elf', out / 'fw.bin', out / 'fw.dis'
    # -x assembler: no C preprocessor. Nothing needs it, and it takes a comment line that starts with
    # `# 1.` or `# if` for a directive; rp2350.S has such lines.
    subprocess.run([CROSS + 'gcc', '-x', 'assembler', f'-march={MARCH}', '-mabi=ilp32', '-nostdlib',
                    '-nostartfiles',
                    *(f'-Wa,--defsym,{name}={value}' for name, value in symbols.items()),
                    *(argument for directory in (ASSEMBLY, *include, out) for argument in ('-I', directory)),
                    '-Wl,--no-warn-rwx-segments', '-T', linker_script, source, '-o', elf], check=True)
    subprocess.run([CROSS + 'objcopy', '-O', 'binary', elf, binary], check=True)
    with open(disassembly, 'w') as file:
        subprocess.run([CROSS + 'objdump', '-d', elf], check=True, stdout=file)
    return elf, binary, disassembly


def build_for_soc(experiment, n_nops, settle_nops, out):
    """Build an experiment's firmware for SealedHazard3's SoC, which every simulator runs.

    experiment: an experiment of EXPERIMENTS. n_nops, settle_nops: its nops, as render takes them. out: the directory to
    build in. It gets experiment.S (render), fw.elf, fw.bin and fw.dis.
    Returns the SocFirmware. Needs the riscv32-none-elf- toolchain and tb_sca on PATH: the SoC's own
    files (platform.S, link_sram.ld) ship with tb_sca, in its share/fw, so a firmware is built against
    the SoC that will run it.

    Raises FileNotFoundError when tb_sca is not on PATH, and RuntimeError when the firmware reaches the
    address of the firmware stimuli.
    """
    tb_sca = shutil.which('tb_sca')
    if tb_sca is None:
        raise FileNotFoundError('tb_sca is not on PATH; run inside `nix develop`')
    soc_files = Path(tb_sca).resolve().parents[1] / 'share' / 'fw'
    _build(experiment, n_nops, settle_nops, out, source=ASSEMBLY / 'soc.S', linker_script=soc_files / 'link_sram.ld',
           include=(soc_files,), symbols={})
    return load_for_soc(experiment, out)


def load_for_soc(experiment, out):
    """The SocFirmware that build_for_soc left in the directory `out`.

    experiment: the experiment it was built from. Needs the riscv32-none-elf- toolchain on PATH.

    Raises RuntimeError when the firmware reaches the address of the firmware stimuli.
    """
    out = Path(out)
    elf, binary, disassembly = out / 'fw.elf', out / 'fw.bin', out / 'fw.dis'
    symbols = subprocess.run([CROSS + 'nm', elf], check=True, capture_output=True, text=True).stdout
    address = {name: int(value, 16) for value, _, name in map(str.split, symbols.splitlines())}
    segments = subprocess.run([CROSS + 'readelf', '-lW', elf], check=True, capture_output=True, text=True).stdout
    base = min(int(fields[3], 16) for fields in map(str.split, segments.splitlines()) if fields[:1] == ['LOAD'])
    firmware = SocFirmware(experiment=experiment, elf=elf, bin=binary, dis=disassembly, base=base,
                           inputs=address['INPUTS'])

    size = binary.stat().st_size
    if base + size > firmware.inputs:
        raise RuntimeError(f'{binary}: {size} bytes from {base:#x} reach the firmware stimuli '
                           f'at {firmware.inputs:#x}')
    log.info('%s: %d bytes from %#x, the firmware stimuli at %#x', binary, size, base, firmware.inputs)
    return firmware


def build_for_rp2350(experiment, uart_baud, n_nops, settle_nops, out):
    """Build an experiment's firmware for the RP2350.

    experiment: an experiment of EXPERIMENTS. uart_baud: the baud rate of the RP2350's UART0, which the host has to
    talk to it at. n_nops, settle_nops: its nops, as render takes them. out: the directory to build in.
    It gets experiment.S (render), fw.elf, fw.bin and fw.dis.
    Returns the Firmware. Needs the riscv32-none-elf- toolchain on PATH.

    Raises ValueError for a baud rate the UART cannot run at.
    """
    if not 0 < uart_baud <= RP2350_MAX_UART_BAUD:
        raise ValueError(f"uart_baud is {uart_baud}; the RP2350's UART0 runs at up to "
                         f'{RP2350_MAX_UART_BAUD} baud')
    elf, binary, disassembly = _build(experiment, n_nops, settle_nops, out, source=ASSEMBLY / 'rp2350.S',
                                      linker_script=ASSEMBLY / 'rp2350.ld', include=(),
                                      symbols={'UART_BAUD': uart_baud})
    log.info('%s: %d bytes for the RP2350, its UART0 at %d baud', binary, binary.stat().st_size, uart_baud)
    return Firmware(experiment=experiment, elf=elf, bin=binary, dis=disassembly)
