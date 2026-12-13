"""
Defines the class for different instruction types (R-Type, I-Type, etc..), and instanciates
instructions based off these types, these isntances define the inputs and outputs to an instruction,
and the function they compute.
TODO: create tests for instructions against the verilog cxxrtl testbench, to make sure we compute
everything correctly.

"""

from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass


class Instruction(ABC):
    """One instruction of an experiment.

    A subclass is an instruction type. It sets:
        INPUTS   the labels of inputs to an instruction (i.e., old_value, operand1, operand2)
                 first input is `old_value`, which is the value that was in the result/rd register
                 and it is replaced by OUTPUT.
        OUTPUT   the labels of outputs to an instruction, an output here is the result of the comuption
                 (i.e., result of XOR, ADD, SUB, etc..)
        These are in the same order as that of the code.

    An instance is one mnemonic of the type: `mnemonic`, as the assembler takes it.
    """

    INPUTS: tuple[str, ...]
    OUTPUT: str
    mnemonic: str

    def __str__(self):
        return self.mnemonic

    @abstractmethod
    def assembly(self, registers):
        """The instruction as a line of assembly. registers: the names of its three registers."""

    @abstractmethod
    def result(self, words):
        """Its OUTPUT for one firmware stimulus, as an int below 2**32. words: its INPUTS there, as ints."""

    @abstractmethod
    def registers_after(self, words):
        """What its registers hold after it, in the order of INPUTS: the harness's reply has these.
        words: its INPUTS for one firmware stimulus, as ints."""


@dataclass(frozen=True)
class RType(Instruction):
    """A register-register instruction: it writes compute(operand1, operand2) to its destination register.

    Its inputs are values, not register numbers: the old value of the destination register, then what
    the registers that rs1 and rs2 name hold.
    compute: the result from the two operands
    """

    mnemonic: str
    compute: Callable[[int, int], int]

    INPUTS = ("old_value", "operand1", "operand2")
    OUTPUT = "result"

    def assembly(self, registers):
        rd, rs1, rs2 = registers
        return f"{self.mnemonic}  {rd}, {rs1}, {rs2}"

    def result(self, words):
        _, operand1, operand2 = words
        return self.compute(operand1, operand2) & 0xFFFFFFFF

    def registers_after(self, words):
        _, operand1, operand2 = words
        return (self.result(words), operand1, operand2)


def signed(word):
    """The 32-bit word as the two's-complement integer it encodes."""
    return word - (word >> 31 << 32)


# What each computes: the RP2350 datasheet, 3.8.1 (instruction set reference).
XOR = RType("xor", lambda a, b: a ^ b)
SLL = RType("sll", lambda a, b: a << (b & 31))
SRL = RType("srl", lambda a, b: a >> (b & 31))
SRA = RType("sra", lambda a, b: signed(a) >> (b & 31))
ADD = RType("add", lambda a, b: a + b)
SUB = RType("sub", lambda a, b: a - b)
AND = RType("and", lambda a, b: a & b)
OR = RType("or", lambda a, b: a | b)
SLT = RType("slt", lambda a, b: int(signed(a) < signed(b)))
SLTU = RType("sltu", lambda a, b: int(a < b))

# M: the multiplies. mulh* are the upper word of the 64-bit product.
MUL = RType("mul", lambda a, b: a * b)
MULH = RType("mulh", lambda a, b: (signed(a) * signed(b)) >> 32)
MULHSU = RType("mulhsu", lambda a, b: (signed(a) * b) >> 32)
MULHU = RType("mulhu", lambda a, b: (a * b) >> 32)

# Zba
SH1ADD = RType("sh1add", lambda a, b: (a << 1) + b)
SH2ADD = RType("sh2add", lambda a, b: (a << 2) + b)
SH3ADD = RType("sh3add", lambda a, b: (a << 3) + b)

# Zbb: those with two sources
ANDN = RType("andn", lambda a, b: a & ~b)
ORN = RType("orn", lambda a, b: a | ~b)
XNOR = RType("xnor", lambda a, b: a ^ ~b)
MIN = RType("min", lambda a, b: a if signed(a) < signed(b) else b)
MINU = RType("minu", lambda a, b: min(a, b))
MAX = RType("max", lambda a, b: b if signed(a) < signed(b) else a)
MAXU = RType("maxu", lambda a, b: max(a, b))
ROL = RType("rol", lambda a, b: (a << (b & 31)) | (a >> (32 - (b & 31))))
ROR = RType("ror", lambda a, b: (a >> (b & 31)) | (a << (32 - (b & 31))))

# Zbs: those with two sources
BCLR = RType("bclr", lambda a, b: a & ~(1 << (b & 31)))
BEXT = RType("bext", lambda a, b: (a >> (b & 31)) & 1)
BINV = RType("binv", lambda a, b: a ^ (1 << (b & 31)))
BSET = RType("bset", lambda a, b: a | (1 << (b & 31)))

# Zbkb: those with two sources
PACK = RType("pack", lambda a, b: ((b & 0xFFFF) << 16) | (a & 0xFFFF))
PACKH = RType("packh", lambda a, b: ((b & 0xFF) << 8) | (a & 0xFF))

# TODO: possibly use a preexisting risc-v assembler/parser of sort to ppulate these easily and exhaustively?
