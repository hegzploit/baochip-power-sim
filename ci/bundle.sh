#!/usr/bin/env bash
# The simulator a CI run needs, as one archive: the 1-thread netlist model that
# `VEXSIM_THREADS=1 ./vexsim-native --netlist build` leaves (what a run reads of it, not its objects,
# nor the boot memory's image, which every run with --bios writes), and the two shared libraries it
# loads that a newer Ubuntu than the one it was built on has under another name or not at all. Only
# those two: vexsim-native puts sim-libs/ on the library path of the simulation, whose shell and
# `script` a copy of this machine's C library or zlib would reach too. Unpacked at the top of this
# repository, vexsim-native finds the model where it would have built it, and the libraries.
#
#   ci/bundle.sh [OUT.tar.zst]
set -euo pipefail
cd "$(dirname "$0")/.."
MODEL=vex-sim/baochip-1x/verilate/build/sim-soc-netlist-1t/gateware
OUT=${1:-baochip-netlist-sim.tar.zst}
[ -x $MODEL/obj_dir/Vsim ] || { echo "no model in $MODEL: build it first" >&2; exit 1; }
stage=$(mktemp -d "${TMPDIR:-/tmp}/bundle.XXXX"); trap 'rm -rf "$stage"' EXIT
mkdir -p "$stage/$MODEL/obj_dir" "$stage/sim-libs"
find $MODEL -maxdepth 1 ! -name obj_dir ! -name gateware ! -name reram_mem.init -exec cp -rL {} "$stage/$MODEL/" \;
cp $MODEL/obj_dir/Vsim "$stage/$MODEL/obj_dir/"
LD_LIBRARY_PATH=$PWD/sim-libs ldd $MODEL/obj_dir/Vsim | awk '/=> \// {print $3}' | grep -E '/lib(json-c|event)[-.]' | xargs -r cp -L -t "$stage/sim-libs"
tar -C "$stage" -c vex-sim sim-libs | zstd -19 -T0 -q -o "$OUT" -f
ls -l "$OUT"; ls "$stage/sim-libs"
