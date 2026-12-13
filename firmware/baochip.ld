/* The boot image of the Baochip-1x in vex-sim: code alone, from the ReRAM's first address, where the
   core's reset vector points. What the firmware keeps is in the SRAM, at addresses baochip.S names. */
OUTPUT_ARCH(riscv)
ENTRY(_start)

MEMORY {
    RERAM (rx) : ORIGIN = 0x60000000, LENGTH = 4M
}

SECTIONS {
    .text : {
        *(.text.init)
        *(.text*)
    } > RERAM
}
