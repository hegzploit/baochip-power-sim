"""An experiment is which instruction sequences run under the trigger, and how their inputs are drawn.

    registers loaded, settle_nops nops, trigger high, n_nops nops, the instructions, n_nops nops,
    trigger low

There are two kinds. An Experiment is a target instruction between two neighbours: an instruction sequence
per target, of three instructions with registers of their own. A RandomSequence is one program of
instructions drawn at random, which share their registers. A family of targets, a triplet with other
neighbours or another program is one more experiment below, added to EXPERIMENTS.

An experiment produces one firmware per capture backend, with its instruction sequences, and its own
firmware stimuli. The nops are the capture backend's (firmware.render): silicon needs them, a simulation
does not. What the firmware stage, the capture backends and the dataset file take of an experiment, either
kind gives:

    name, seed                  what it is called, and the seed of its draw
    sequence_names              its instruction sequences by instruction_sequence_index, a label each in
                                the firmware
    registers                   the registers a firmware stimulus's words go to, in their order
    assembly(index)             the instructions of an instruction sequence, as lines of assembly
    firmware_stimulus_dtype, draw_firmware_stimuli(count), expected_outputs(firmware_stimuli)
    registers_after(stimulus)   what the registers hold after its instruction sequence, in their order
    dataset_attributes          what a dataset file records of it besides its name and seed
"""

import math
from dataclasses import dataclass, field

import numpy as np
from numpy.lib.recfunctions import unstructured_to_structured

from .instructions import (ADD, AND, ANDN, BCLR, BEXT, BINV, BSET, MAX, MAXU, MIN, MINU, MUL, MULH, MULHSU,
                           MULHU, OR, ORN, PACK, PACKH, ROL, ROR, SH1ADD, SH2ADD, SH3ADD, SLL, SLT, SLTU, SRA,
                           SRL, SUB, XNOR, XOR, Instruction, RType)

TRIPLET_REGISTERS = {
    "prev": ("s2", "s3", "s4"),
    "target": ("s5", "s6", "s7"),
    "next": ("s8", "s9", "s10"),
}
# The stimuli of each FvR group, fixed or random, that a chunk holds for every instruction sequence.
N_PER_FVR_GROUP = 50
# in a fvr dataset, this is what we set registers in the fixed group to.
FIXED = 0xFFFFFFFF
# The registers of a RandomSequence, which its instructions read and write and its firmware stimuli load: every
# register but zero, ra, sp, gp and tp, and those the harness sets between loading the registers and the
# instruction sequence, a3, t4, t5 and t6 (harness.S).
SEQUENCE_REGISTERS = ("t0", "t1", "t2", "s0", "s1", "a0", "a1", "a2", "a4", "a5", "a6", "a7",
                      "s2", "s3", "s4", "s5", "s6", "s7", "s8", "s9", "s10", "s11", "t3")


class _FixedVsRandom:
    """The draw of an experiment's firmware stimuli, the same for either kind. A subclass has seed,
    sequence_names, inputs_dtype and firmware_stimulus_dtype."""

    def draw_firmware_stimuli(self, count):
        """The experiment's firmware stimuli 0..count-1, as a table of firmware_stimulus_dtype.

        count: the number of stimuli, at least 1.
        In the table, firmware_stimuli["inputs"] has the experiment's inputs_dtype.

        The stimuli come in chunks. A chunk holds N_PER_FVR_GROUP fixed and as many random stimuli of
        every instruction sequence, shuffled. One generator, seeded with the experiment's seed, draws
        the chunks in turn. A smaller count therefore gives the same first stimuli: stimulus i is the
        same on every capture backend and in every run. Every input of a fixed stimulus is FIXED.
        """
        if count < 1:
            raise ValueError(
                f"count is {count}; a draw has at least 1 firmware stimulus"
            )
        rng = np.random.default_rng(self.seed)
        stimuli_per_chunk = 2 * N_PER_FVR_GROUP * len(self.sequence_names)
        chunk_count = math.ceil(count / stimuli_per_chunk)
        chunks = [self._stimuli_chunk(rng) for _ in range(chunk_count)]
        return np.concatenate(chunks)[:count]

    def _stimuli_chunk(self, rng):
        """The next chunk of the firmware stimuli from the generator rng: N_PER_FVR_GROUP fixed and
        as many random stimuli of every instruction sequence, shuffled."""
        n_sequences = len(self.sequence_names)
        # Before the shuffle: the instruction sequences in turn, each with its fixed stimuli first.
        ordered_index = np.repeat(np.arange(n_sequences), 2 * N_PER_FVR_GROUP)
        ordered_fixed = np.tile(np.repeat([True, False], N_PER_FVR_GROUP), n_sequences)
        shuffle = rng.permutation(len(ordered_fixed))

        stimuli = np.empty(len(shuffle), self.firmware_stimulus_dtype)
        stimuli["instruction_sequence_index"] = ordered_index[shuffle]
        stimuli["fixed"] = ordered_fixed[shuffle]
        # The shuffle is drawn before the words, and the words in one call: the order the generator
        # is used in decides the stimuli.
        words_shape = stimuli["inputs"].shape + (len(self.inputs_dtype),)
        random_words = rng.integers(0, 2**32, size=words_shape, dtype=np.uint32)
        fixed = stimuli["fixed"].reshape((len(stimuli),) + (1,) * (len(words_shape) - 1))
        words = np.where(fixed, FIXED, random_words)
        stimuli["inputs"] = unstructured_to_structured(words, self.inputs_dtype)
        return stimuli


@dataclass(frozen=True)
class Experiment(_FixedVsRandom):
    """A target instruction between two neighbours.

    name        what the experiment is called on the command line and in its datasets' paths
    seed        the seed of its firmware stimuli
    prev, next  the neighbours, the same in every firmware stimulus
    targets     the instructions the target is one of: a firmware stimulus's
                instruction_sequence_index picks which

    prev, target and next each get three registers of their own (TRIPLET_REGISTERS). Nothing is
    forwarded then, and every operand comes from the register file. The neighbours get random operands
    too, so the target's transitions differ from its values (after a nop they would be equal).

    A firmware stimulus is what the firmware is given for one run: its instruction_sequence_index,
    whether it is of the fixed group, and the inputs of its three instructions. draw_firmware_stimuli
    gives them as one table, and expected_outputs what the instructions write for each. Both hold one
    record per instruction, and an instruction is found by its position, not by a name: 0 is prev, 1
    the target, 2 next. The nops of the instruction sequence take no inputs and have no position. A
    transition into an instruction is then its record against the one before it, however many
    instructions there are.

    Raises ValueError unless the instructions have the same inputs and output, one input per register
    of their position, and the targets have different mnemonics. A record has one set of fields, the
    harness has nowhere but a register to put a word, and a mnemonic names its target's instruction sequence in the
    firmware.
    """

    name: str
    seed: int
    prev: Instruction
    targets: tuple[Instruction, ...]
    next: Instruction

    def __post_init__(self):
        if not self.targets:
            raise ValueError(f"{self.name}: an experiment has at least one target")
        fields = {
            (instruction.INPUTS, instruction.OUTPUT)
            for instruction in (self.prev, *self.targets, self.next)
        }
        if len(fields) > 1:
            raise ValueError(
                f"{self.name}: its instructions have the inputs and output {sorted(fields)}; "
                f"a firmware stimulus holds one record per instruction, all of the same fields"
            )
        mnemonics = [target.mnemonic for target in self.targets]
        if len(set(mnemonics)) < len(mnemonics):
            raise ValueError(
                f"{self.name}: the targets {mnemonics} repeat a mnemonic, "
                f"which names an instruction sequence of the firmware"
            )
        for role, instruction in self.instructions(0).items():
            if len(instruction.INPUTS) != len(TRIPLET_REGISTERS[role]):
                raise ValueError(
                    f"{self.name}: {type(instruction).__name__} has {len(instruction.INPUTS)} inputs "
                    f"for the {len(TRIPLET_REGISTERS[role])} registers of its position"
                )

    def __str__(self):
        return self.name

    @property
    def sequence_names(self):
        """Its instruction sequences' names, by instruction_sequence_index: its targets' mnemonics."""
        return tuple(target.mnemonic for target in self.targets)

    @property
    def registers(self):
        """The registers of a firmware stimulus's words, in their order: each position's three (TRIPLET_REGISTERS),
        prev's first."""
        return tuple(register for of_position in TRIPLET_REGISTERS.values() for register in of_position)

    @property
    def dataset_attributes(self):
        """What a dataset file records of the experiment besides its name and seed: its targets' mnemonics."""
        return {"targets": list(self.sequence_names)}

    def assembly(self, instruction_sequence_index):
        """The three instructions of an instruction sequence, as lines of assembly."""
        return [instruction.assembly(TRIPLET_REGISTERS[role])
                for role, instruction in self.instructions(instruction_sequence_index).items()]

    def registers_after(self, firmware_stimulus):
        """What the registers hold after the instruction sequence of one firmware stimulus, as ints in the order
        of `registers` (Instruction.registers_after)."""
        instructions = self.instructions(int(firmware_stimulus["instruction_sequence_index"]))
        return [word
                for instruction, inputs in zip(instructions.values(), firmware_stimulus["inputs"])
                for word in instruction.registers_after(inputs.tolist())]

    def instructions(self, instruction_sequence_index):
        """The experiment's three instructions for this instruction_sequence_index, by role, in order."""
        if not 0 <= instruction_sequence_index < len(self.targets):
            raise ValueError(
                f"{self.name}: instruction_sequence_index {instruction_sequence_index} "
                f"is not one of 0..{len(self.targets) - 1}"
            )
        return {
            "prev": self.prev,
            "target": self.targets[instruction_sequence_index],
            "next": self.next,
        }

    @property
    def inputs_dtype(self):
        """The dtype of one instruction's inputs: a '<u4' field per word, in protocol order."""
        return np.dtype([(name, "<u4") for name in self.targets[0].INPUTS])

    @property
    def outputs_dtype(self):
        """The dtype of one instruction's output: a '<u4' field."""
        return np.dtype([(self.targets[0].OUTPUT, "<u4")])

    @property
    def firmware_stimulus_dtype(self):
        """The dtype of a firmware stimulus: its instruction_sequence_index, whether it is of the fixed
        group, and the inputs of its instructions by position (inputs_dtype each)."""
        positions = len(TRIPLET_REGISTERS)
        return np.dtype(
            [
                ("instruction_sequence_index", "u1"),
                ("fixed", "?"),
                ("inputs", self.inputs_dtype, (positions,)),
            ]
        )

    def expected_outputs(self, firmware_stimuli):
        """What the instructions write for each firmware stimulus, as Instruction.result computes it:
        a table of outputs_dtype of the shape (stimuli, positions), as the stimuli's inputs have.

        firmware_stimuli: stimuli of draw_firmware_stimuli, or one of them, which gives the outputs
        of its positions alone.
        """
        stimuli = np.atleast_1d(firmware_stimuli)
        outputs = np.empty(stimuli["inputs"].shape, self.outputs_dtype)
        # ponytail: a Python loop over the stimuli; group them by instruction sequence if a large draw
        # makes it slow
        for index, stimulus in enumerate(stimuli):
            instructions = self.instructions(stimulus["instruction_sequence_index"])
            pairs = zip(instructions.values(), stimulus["inputs"])
            for position, (instruction, inputs) in enumerate(pairs):
                result = instruction.result(inputs.tolist())
                outputs[instruction.OUTPUT][index, position] = result
        return outputs.reshape(np.shape(firmware_stimuli) + outputs.shape[1:])


@dataclass(frozen=True)
class RandomSequence(_FixedVsRandom):
    """One program of instructions drawn at random, which every firmware stimulus runs.

    name             what the experiment is called on the command line and in its datasets' paths
    seed             the seed of its program and of its firmware stimuli
    instruction_set  the instructions the program's are drawn from
    length           how many instructions the program has

    The program (`program`, each instruction with its destination and two source registers) holds every
    instruction of instruction_set once, and as many more as length leaves, each drawn uniformly from it, in
    an order drawn at random. Each instruction's registers are drawn uniformly from SEQUENCE_REGISTERS, its
    two sources different. The registers are shared, so an instruction reads what earlier ones wrote: the
    one just before it, through the core's forwarding. Its one instruction sequence is the program between
    the nops.

    A firmware stimulus gives the registers their values before the program: its inputs are a word per
    register of SEQUENCE_REGISTERS, every one FIXED in the fixed group. expected_outputs holds what each
    instruction writes, by its place in the program.

    Raises ValueError unless instruction_set holds register-register instructions (RType's inputs, one per
    register) of different mnemonics, and when length is below their number.
    """

    name: str
    seed: int
    instruction_set: tuple[Instruction, ...]
    length: int
    program: tuple = field(init=False, repr=False, compare=False)

    def __post_init__(self):
        other_inputs = [instruction.mnemonic for instruction in self.instruction_set
                        if instruction.INPUTS != RType.INPUTS]
        if not self.instruction_set or other_inputs:
            raise ValueError(f"{self.name}: a program is drawn from register-register instructions; "
                             f"{other_inputs or 'none'} are not")
        mnemonics = [instruction.mnemonic for instruction in self.instruction_set]
        if len(set(mnemonics)) < len(mnemonics):
            raise ValueError(f"{self.name}: the instruction set {mnemonics} repeats a mnemonic")
        if self.length < len(self.instruction_set):
            raise ValueError(f"{self.name}: a program of {self.length} instructions cannot hold each of the "
                             f"{len(self.instruction_set)} of its instruction set")
        # A generator of its own: the firmware stimuli's is seeded with the seed alone (draw_firmware_stimuli).
        rng = np.random.default_rng([self.seed, 0])
        more = rng.integers(len(self.instruction_set), size=self.length - len(self.instruction_set))
        order = rng.permutation(np.concatenate([np.arange(len(self.instruction_set)), more]))
        program = []
        for index in order:
            destination = SEQUENCE_REGISTERS[rng.integers(len(SEQUENCE_REGISTERS))]
            source1, source2 = (SEQUENCE_REGISTERS[register]
                                for register in rng.choice(len(SEQUENCE_REGISTERS), size=2, replace=False))
            program.append((self.instruction_set[index], (destination, source1, source2)))
        object.__setattr__(self, "program", tuple(program))

    def __str__(self):
        return self.name

    @property
    def sequence_names(self):
        """Its one instruction sequence's name."""
        return ("program",)

    @property
    def registers(self):
        """The registers of a firmware stimulus's words, in their order: SEQUENCE_REGISTERS."""
        return SEQUENCE_REGISTERS

    @property
    def dataset_attributes(self):
        """What a dataset file records of the experiment besides its name and seed: its program, an instruction
        a line, as the assembler takes it."""
        return {"program": self.assembly(0)}

    @property
    def inputs_dtype(self):
        """The dtype of a firmware stimulus's inputs: a '<u4' field per register, in the order of `registers`."""
        return np.dtype([(register, "<u4") for register in SEQUENCE_REGISTERS])

    @property
    def outputs_dtype(self):
        """The dtype of one instruction's output: a '<u4' field."""
        return np.dtype([(self.instruction_set[0].OUTPUT, "<u4")])

    @property
    def firmware_stimulus_dtype(self):
        """The dtype of a firmware stimulus: its instruction_sequence_index, whether it is of the fixed
        group, and the registers' values before the program (inputs_dtype)."""
        return np.dtype(
            [
                ("instruction_sequence_index", "u1"),
                ("fixed", "?"),
                ("inputs", self.inputs_dtype),
            ]
        )

    def assembly(self, instruction_sequence_index):
        """The program, as lines of assembly. instruction_sequence_index: 0, its one instruction sequence."""
        if instruction_sequence_index != 0:
            raise ValueError(f"{self.name}: instruction_sequence_index {instruction_sequence_index}; "
                             f"the experiment has one instruction sequence, 0")
        return [instruction.assembly(registers) for instruction, registers in self.program]

    def _run(self, words):
        """Run the program on words, register -> its value as an int, which it changes as the program does.
        Returns what each instruction writes, in the program's order."""
        written = []
        for instruction, (destination, source1, source2) in self.program:
            words[destination] = instruction.result((words[destination], words[source1], words[source2]))
            written.append(words[destination])
        return written

    def expected_outputs(self, firmware_stimuli):
        """What each instruction of the program writes, as Instruction.result computes it: a table of
        outputs_dtype of the shape (stimuli, length).

        firmware_stimuli: stimuli of draw_firmware_stimuli, or one of them, which gives the shape (length,).
        Raises ValueError for an instruction_sequence_index other than 0.
        """
        stimuli = np.atleast_1d(firmware_stimuli)
        if np.any(stimuli["instruction_sequence_index"] != 0):
            raise ValueError(f"{self.name}: the experiment has one instruction sequence, 0")
        outputs = np.empty((len(stimuli), self.length), self.outputs_dtype)
        (name,) = self.outputs_dtype.names
        # shortcut: a Python loop over the stimuli and the instructions; compute each instruction for all the
        # stimuli at once if a large draw makes a dataset file slow to start
        for index, inputs in enumerate(stimuli["inputs"].tolist()):
            outputs[name][index] = self._run(dict(zip(SEQUENCE_REGISTERS, inputs)))
        return outputs.reshape(np.shape(firmware_stimuli) + (self.length,))

    def registers_after(self, firmware_stimulus):
        """What the registers hold after the program for one firmware stimulus, as ints in the order of
        `registers`."""
        words = dict(zip(SEQUENCE_REGISTERS, firmware_stimulus["inputs"].tolist()))
        self._run(words)
        return [words[register] for register in SEQUENCE_REGISTERS]


# maybe in the future we can separate this out by family (i.e., shifts together, alu together, etc..)
RTYPE = Experiment(
    "rtype",
    seed=1,
    prev=XOR,
    next=XOR,
    targets=(XOR, SLL, SRL, SRA, ADD, SUB, AND, OR, SLT, SLTU),
)

# rtype's xor alone, for a long run of the simulators on one instruction sequence. Seed 7: the simulators
# measure the trigger on the first two stimuli, which have to differ, and seeds 5 and 6 start with two fixed ones.
XOR_ONLY = Experiment(
    "xor",
    seed=7,
    prev=XOR,
    next=XOR,
    targets=(XOR,),
)

# An experiment's targets take the same number of cycles, as a dataset file is of one trigger length: one
# each here on the RP2350 (datasheet, 3.8.7; measured 2026-11-27), the multiplies too.
MULTIPLY = Experiment(
    "multiply",
    seed=2,
    prev=XOR,
    next=XOR,
    targets=(MUL, MULH, MULHSU, MULHU),
)

# The instructions of Zba, Zbb, Zbs and Zbkb with two source registers.
BITMANIP = Experiment(
    "bitmanip",
    seed=3,
    prev=XOR,
    next=XOR,
    targets=(SH1ADD, SH2ADD, SH3ADD, ANDN, ORN, XNOR, MIN, MINU, MAX, MAXU, ROL, ROR, BCLR, BEXT, BINV, BSET,
             PACK, PACKH),
)

# A program drawn from the instructions of the experiments above.
RANDOM_SEQUENCE = RandomSequence(
    "random-sequence",
    seed=4,
    instruction_set=RTYPE.targets + MULTIPLY.targets + BITMANIP.targets,
    length=50,
)

EXPERIMENTS = {experiment.name: experiment for experiment in (RTYPE, XOR_ONLY, MULTIPLY, BITMANIP, RANDOM_SEQUENCE)}
