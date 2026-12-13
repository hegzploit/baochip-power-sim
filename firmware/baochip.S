# The platform of the Baochip-1x as vex-sim simulates it: the VexRiscv core complex, as RTL or as the
# taped-out netlist, in its LiteX testbench SoC. harness.S (pre-silicon-flow) says what a platform file
# defines for it; this one follows that flow's soc.S.
#
# The firmware is the boot image: it runs from the ReRAM's first address, where the core's reset vector
# points. The firmware stimuli of a run follow it in the image at INPUTS (SocFirmware.memory_image): how
# many there are, then each one as words, its index first. The firmware cannot write the ReRAM, so it
# keeps the stimulus to read next and the count left in the SRAM.
#
# The trigger and the replies share `report`, a CSR of the testbench SoC that nothing in the design reads
# and the testbench prints every change of (finisher.v, "Report update", with
# patches/testbench-prints-report-csr.patch). A store to it costs 6 cycles; a character on the debug UART
# costs 112, and the core complex's own `wtest`, which the testbench prints unpatched, has no output in
# the netlist.
# `report` is not when the instructions run. A store to it goes out over the AXI bus while the core runs
# on, and `report` changes 13 to 17 cycles after the store was in the execute stage (measured, it varies
# from stimulus to stimulus): a three-instruction sequence is over 11 cycles before `report` shows its
# trigger. The cycles of an instruction sequence are those the execute stage's PC is in it
# (power.py, sequence_runs).
#   trigger   bit 11. An instruction sequence's trigger-high store writes TRIGGER_MASK. Its trigger-low
#             store lands 8 above, where no CSR is, and the first write of the reply lowers the trigger,
#             once the registers are stored, for soc.S's reason: until then a firmware stimulus runs the
#             same code on the same data wherever it is in the image.
#   reply     the index, then the registers, each word as two writes: its low half, then its high half
#             with bit 28 set, each in bits 27:12. Bit 11 stays clear, and every write changes the value,
#             which is what gets it printed.
#   start     1 << 28, once, before the first firmware stimulus.
#   trap      0xE in the top nibble with mcause in bits 27:12, then mepc as a word of a reply.

.equ INPUTS,        0x60008000     # in the ReRAM (0x60000000, 4 MiB)
.equ STACK_TOP,     0x61001000     # in the SRAM (0x61000000, 2 MiB)
.equ NEXT_STIMULUS, STACK_TOP      # SRAM words above the stack: the firmware stimulus the harness reads
.equ STIMULI_LEFT,  STACK_TOP + 4  # next, and how many are left to run

.equ SIM_DONE,      0x40081000     # testbench CSR `done`: 1 ends the simulation
.equ REPORT,        0x40081008     # testbench CSR `report`
.equ HIGH_HALF,     1 << 28

.equ TRIGGER_ADDRESS, REPORT
.equ TRIGGER_MASK,    0x800        # the RP2350's word (GPIO11)

# A word of a reply, from t1, as two writes to `report`: t0 holds its address, a2 HIGH_HALF. Clobbers t2.
.macro REPORT_WORD
    slli t2, t1, 16
    srli t2, t2, 4
    sw   t2, 0(t0)
    srli t2, t1, 16
    slli t2, t2, 12
    or   t2, t2, a2
    sw   t2, 0(t0)
.endm

.section .text.init
.global _start
_start:
    la   t0, trap
    csrw mtvec, t0
    li   sp, STACK_TOP
    li   t0, INPUTS
    lw   t1, 0(t0)                 # how many firmware stimuli the image holds
    addi t0, t0, 4
    li   t2, NEXT_STIMULUS
    sw   t0, 0(t2)
    sw   t1, 4(t2)                 # STIMULI_LEFT
    li   t0, REPORT
    li   t1, HIGH_HALF             # the start of a run
    sw   t1, 0(t0)
1:  li   t0, STIMULI_LEFT
    lw   t1, 0(t0)
    beqz t1, quit
    addi t1, t1, -1
    sw   t1, 0(t0)
    call target_func
    j    1b
quit:
    li   t0, SIM_DONE
    li   t1, 1
    sw   t1, 0(t0)
2:  j    2b

# A trap reports and ends the run, where the reset value of mtvec would start it again.
.p2align 2
trap:
    li   t0, REPORT
    li   a2, HIGH_HALF
    csrr t1, mcause
    slli t1, t1, 16
    srli t1, t1, 4
    li   t2, 0xE0000000
    or   t1, t1, t2
    sw   t1, 0(t0)
    csrr t1, mepc
    REPORT_WORD
    j    quit

.section .text

# This VexRiscv has no Zba. harness.S indexes its table of instruction sequences with one sh2add, of a3,
# which nothing reads after it.
.macro sh2add rd, rs1, rs2
    slli \rs1, \rs1, 2
    add  \rd, \rs1, \rs2
.endm

.macro READ_FIRMWARE_STIMULUS
    li   t0, NEXT_STIMULUS
    lw   t0, 0(t0)
    lw   t1, 0(t0)
    sw   t1, SEQUENCE_INDEX(sp)
    .set stimulus_word, 0
    .rept NWORDS
    lw   t1, (4 + 4 * stimulus_word)(t0)
    sw   t1, (BUF + 4 * stimulus_word)(sp)
    .set stimulus_word, stimulus_word + 1
    .endr
    # As soc.S: a register left with the stimulus's address would differ with its place in the image.
    li   t0, 0
.endm

.macro WRITE_REPLY
    li   t0, REPORT
    li   a2, HIGH_HALF
    lw   t1, SEQUENCE_INDEX(sp)
    REPORT_WORD                    # its first write lowers the trigger
    .set stimulus_word, 0
    .rept NWORDS
    lw   t1, (BUF + 4 * stimulus_word)(sp)
    REPORT_WORD
    .set stimulus_word, stimulus_word + 1
    .endr
    li   t0, NEXT_STIMULUS
    lw   t1, 0(t0)
    addi t1, t1, 4 + 4 * NWORDS
    sw   t1, 0(t0)
.endm

.include "harness.S"
