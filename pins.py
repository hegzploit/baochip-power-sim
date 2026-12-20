#!/usr/bin/env python3
"""Where the netlist's cell outputs are in its Verilator model, for the model to count their toggles
(toggles.cpp).

    pins.py OBJ_DIR

OBJ_DIR is that of a verilated netlist model: bin/verilator runs this when vexsim-native builds one. It
gets pins.inc, a line per cell output: PIN(its variable in the model's root, its width), or
CONSTANT(its width) for a tie cell's. The directory above gets pins.txt, their names in the same order: `module TOP->module sim->...
->module U123->Z`, and `qa [21:0]` for a RAM's output.

Verilator's code for a dump says both. Its declarations give every signal of the design a code, scope by
scope (trace_init_*), and its code for a full dump has the C++ expression of each code's value:
bufp->fullBit(oldp+code,(expression)). A cell is a scope that holds no scope, and its outputs are what it
declares as such.
"""
import re
import sys
from pathlib import Path

NETLIST = ['sim', 'cram_axi', 'u_netlist']        # below the dump's TOP


def main(obj_dir):
    text = ''.join(path.read_text() for path in sorted(obj_dir.glob('V*__Trace__*__Slow.cpp')))
    functions = dict(re.findall(r'^VL_ATTR_COLD void (\w+)\([^\n]*\{$(.*?)^\}', text, re.M | re.S))
    # The declarations are in functions, each a piece of the hierarchy, that call one another.
    declarations = {name: re.findall(r'VL_TRACE_PUSH_PREFIX\(tracep, "([^"]+)"|(VL_TRACE_POP_PREFIX)|'
                                     r'(\w+trace_init_sub\w+)\(vlSelf, tracep\);|'
                                     r'VL_TRACE_DECL_\w+\(tracep,c\+(\d+),\d+,"([^"]+)",-?\d+, \w+::(\w+), '
                                     r'\w+::\w+, \w+::\w+((?:, ?\d+)*)\);', body)
                    for name, body in functions.items() if '_trace_init_' in name}
    design = {}                                   # a scope: its scopes by name and, under None, its outputs
    open_scopes = [design]

    def declare(function):
        for push, pop, call, code, name, direction, numbers in declarations[function]:
            if push:
                open_scopes.append(open_scopes[-1].setdefault(push, {}))
            elif pop:
                open_scopes.pop()
            elif call:
                declare(call)
            elif direction == 'OUTPUT':
                high, low = map(int, numbers.split(',')[-2:]) if numbers else (0, 0)
                open_scopes[-1].setdefault(None, []).append((code, name, high - low + 1))
    declare(next(name for name in declarations if name.endswith('_trace_init_top')))

    def outputs(scope, path):
        inner = [name for name in scope if name]
        for name in inner:
            yield from outputs(scope[name], path + [name])
        if not inner:
            for code, name, width in scope.get(None, []):
                yield code, width, '->'.join([f'module {part}' for part in path]
                                             + [name if width == 1 else f'{name} [{width - 1}:0]'])
    netlist = design
    for name in NETLIST:
        netlist = netlist[name]
    pins = list(outputs(netlist, ['TOP'] + NETLIST))
    # The values, of up to 64 bits: fullBit and fullCData to fullQData, those with the width after the
    # value. Functions that write codes relative to an offset of theirs, for a type's members, are not read.
    values = {}
    for body in functions.values():
        if 'bufp->oldp(vlSymsp->__Vm_baseCode)' in body:
            values.update(re.findall(r'bufp->full(?:Bit|[CSIQ]Data)\(oldp\+(\d+),\((.*?)\)(?:,\d+)?\);\n', body))
    lines = []
    for code, width, name in pins:
        value = values.get(code, '')
        if re.fullmatch(r'vlSelfRef\.\w+', value):
            lines.append(f'PIN({value.removeprefix("vlSelfRef.")}, {width})\n')
        elif re.fullmatch(r'\d+U', value):
            lines.append(f'CONSTANT({width})\n')
        else:
            raise SystemExit(f'{obj_dir}: the value of {name} (code {code}) is not a variable: "{value}"')
    (obj_dir / 'pins.inc').write_text(''.join(lines))
    (obj_dir.parent / 'pins.txt').write_text(''.join(f'{name}\n' for _, _, name in pins))
    print(f'{len(pins)} cell outputs in {obj_dir}/pins.inc')


if __name__ == '__main__':
    main(Path(sys.argv[1]))
