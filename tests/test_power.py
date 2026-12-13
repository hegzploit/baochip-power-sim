"""The parts of power.py and experiment.py that need no simulation.

    python3 tests/test_power.py
"""
import sys
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import power  # noqa: E402
from experiment import commented  # noqa: E402
from pre_silicon_flow.firmware import render  # noqa: E402
from pre_silicon_flow.firmware.experiment import EXPERIMENTS  # noqa: E402

# The runs of an instruction sequence, from the address in the execute stage per cycle (-1: none).
addresses = np.array([-1, 8, 8, 12, -1, 16, 20, 20, 4, 8, 12, 16, 20, -1])
assert power.sequence_runs(addresses, 8, 20) == [(1, 7), (9, 4)]

# Where a cell output is, from ntofu's name of it.
CPU = 'module TOP->module sim->module cram_axi->module u_netlist->module VexRiscvAxi4->'
for pin, where in [
        ('module decode_to_execute_RS2_reg_12_->Q', 'register VexRiscvAxi4.decode_to_execute_RS2'),
        ('module RegFilePlugin_regFile_reg_9__9_6_->module U2->Q', 'register VexRiscvAxi4.RegFilePlugin_regFile[9]'),
        ('module memory_AesZknPlugin_rom_storage->module data_reg_3_->Q',
         'register VexRiscvAxi4.memory_AesZknPlugin_rom_storage.data'),
        ('module U4371->CO', 'logic of VexRiscvAxi4'),
        ('module m_ifaces_1__reg_inst->module U7->ZN', 'logic of VexRiscvAxi4.m_ifaces_1__reg_inst'),
        ('module dataCache_1->module ways_0_data->module gen_RAM_DP_1024_32_wrmask1_m->qa [31:0]',
         'RAM VexRiscvAxi4.dataCache_1.ways_0_data')]:
    assert power.place(CPU + pin) == where, (pin, power.place(CPU + pin))


# A disassembly: the instructions by address, without objdump's guess of a load's address, and the labels.
import tempfile  # noqa: E402

with tempfile.TemporaryDirectory() as directory:
    listing = Path(directory) / 'fw.dis'
    listing.write_text('600000b0 <sequence_routine>:\n'
                       '600000b0:\t01eea023          \tsw\tt6,0(t5)\n'
                       '600000b8:\t00c12283          \tlw\tt0,12(sp) # 6100100c <STIMULI_LEFT+0x8>\n'
                       '600000bc:\t0080006f          \tj\t600000c4 <over>\n')
    assert power.disassembly(listing) == ({0x600000b0: 'sw t6,0(t5)', 0x600000b8: 'lw t0,12(sp)',
                                           0x600000bc: 'j 600000c4 <over>'}, {'sequence_routine': 0x600000b0})

# The comments of a generated experiment.S add nothing to what is assembled.
def assembled(text):
    return [line.split('#')[0].rstrip() for line in text.splitlines() if line.split('#')[0].strip()]


for experiment in EXPERIMENTS.values():
    rendered = render(experiment, 1, 0)
    assert assembled(commented(rendered, experiment)) == assembled(rendered), experiment
print('ok')
