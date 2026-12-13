# The harness: the part of the firmware around the instruction sequences, the same on every platform.
#
# A platform file (soc.S, rp2350.S) includes this file after it has defined what differs between
# platforms:
#   READ_FIRMWARE_STIMULUS  a macro: the next firmware stimulus's index of its instruction sequence to
#                           SEQUENCE_INDEX(sp), and its NWORDS words to BUF(sp) on
#   WRITE_REPLY             a macro: the reply, from the same places
#   TRIGGER_ADDRESS         where an instruction sequence's trigger-high store goes. Its trigger-low store
#                           goes 8 above
#   TRIGGER_MASK            the word both stores write
# The macros run in target_func's frame, its ra saved, and may clobber ra, a0-a2 and t0-t2.
#
# The experiment is experiment.S, which firmware.render writes: its instruction sequences, one per
# target, their table, the macros that move the words of a firmware stimulus between the stack and
# the registers, and SETTLE_NOPS.
#
# target_func runs one firmware stimulus. It reads the index of its instruction sequence and its NWORDS
# words (Firmware.firmware_stimulus_bytes), loads the words into the registers and runs the instruction
# sequence. Then it writes the reply: the index, then the registers, as the platform sends them (the words
# on the SoC, their CRC-32 on the RP2350: Firmware.reply_bytes). An unknown index runs no instruction
# sequence, so the trigger never rises and the reply is of the words as they came. From load_registers to write_reply, the code is the same on every platform.

.include "experiment.S"

.equ BUF,            4             # stack: 0 = ra, then the words, then the sequence's index
.equ SEQUENCE_INDEX, BUF + 4 * NWORDS
.equ FRAME,          (SEQUENCE_INDEX + 4 + 15) & -16

.global target_func
target_func:
    addi sp, sp, -FRAME
    sw   ra, 0(sp)
    READ_FIRMWARE_STIMULUS

    # Everything from here to the jalr is outside the trigger. The registers are loaded first, then
    # SETTLE_NOPS nops pass: the loads overwrite the previous firmware stimulus's values, and what that
    # draws from the supply has to have died away by the trigger.
load_registers:
    LOAD_REGISTERS BUF
    .rept SETTLE_NOPS
    nop
    .endr
    lw   a3, SEQUENCE_INDEX(sp)
    li   t4, NSEQUENCES
    bgeu a3, t4, 2f
    la   t4, sequences
    sh2add t4, a3, t4
    lw   t4, 0(t4)
    # lui + addi, not li: li takes one instruction or two with the constant, and the platforms have to
    # run the same instructions.
    lui  t5, %hi(TRIGGER_ADDRESS)
    addi t5, t5, %lo(TRIGGER_ADDRESS)
    lui  t6, %hi(TRIGGER_MASK)
    addi t6, t6, %lo(TRIGGER_MASK)
    jalr ra, 0(t4)                 # the instruction sequence raises and lowers the trigger
2:  STORE_REGISTERS BUF

write_reply:
    WRITE_REPLY
    lw   ra, 0(sp)
    addi sp, sp, FRAME
    ret
