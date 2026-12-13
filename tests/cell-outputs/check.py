#!/usr/bin/env python3
"""Check that the Verilator flags the netlist model is built with (vexsim-native) keep every cell's
output pin a signal of its own in the dump.

    tests/cell-outputs/check.py

top.v has the cases the netlist is full of: a chain of buffers, the same inverter twice, the same gate
twice, a buffer into a bit of a bus, a flop into a buffer. Verilator gives each traced name a code, and
names with one code are one signal of the dump: the codes are read from the tracing code it generates.
By default the 10 cell outputs are 5 signals.
"""
import collections
import glob
import re
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
DRIVER = HERE.parents[1] / 'vexsim-native'


def signals_of_cell_outputs(flags):
    """Build top.v with the flags. Returns the cell output pins by the code of their signal."""
    with tempfile.TemporaryDirectory() as build:
        subprocess.run(['verilator', '--cc', HERE / 'top.v', '--top-module', 'top', '--trace-fst', '-O3',
                        '--no-timing', '-Wno-fatal', '-Wno-lint', '--Mdir', build, *flags],
                       check=True, capture_output=True)
        text = ''.join(Path(file).read_text() for file in sorted(glob.glob(build + '/V*__Trace__*Slow.cpp')))
    scope, pins = [], collections.defaultdict(list)
    for match in re.finditer(r'VL_TRACE_PUSH_PREFIX\(tracep, "(?P<push>[^"]*)"|(?P<pop>VL_TRACE_POP_PREFIX)|'
                             r'VL_TRACE_DECL_\w+\(tracep,c\+(?P<code>\d+),\d+,"(?P<name>[^"]+)"[^;\n]*OUTPUT', text):
        if match['push'] is not None:
            scope.append(match['push'])
        elif match['pop']:
            scope.pop()
        elif len(scope) >= 2:                       # below the top module: a cell's pin
            pins[int(match['code'])].append('.'.join(scope[1:] + [match['name']]))
    return pins


def main():
    flags = re.search(r'VEXSIM_VERILATOR_FLAGS="([^"]+)"', DRIVER.read_text()).group(1).split()
    default, ours = signals_of_cell_outputs([]), signals_of_cell_outputs(flags)
    outputs = sum(map(len, ours.values()))
    print(f'default: {sum(map(len, default.values()))} cell outputs are {len(default)} signals')
    print(f'{" ".join(flags)}: {outputs} cell outputs are {len(ours)} signals')
    shared = sorted(group for group in ours.values() if len(group) > 1)
    if outputs != 10 or shared:
        sys.exit(f'cell outputs share a signal: {shared}')


if __name__ == '__main__':
    main()
