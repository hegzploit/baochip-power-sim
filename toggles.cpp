// The toggle count of the netlist model (vexsim-native --toggles FIRST,LAST).
//
// With VEXSIM_TOGGLES=FIRST,LAST in the environment (addresses, in hex) the model dumps nothing. It counts
// how often each cell output toggles in each clock cycle in which the address in the CPU's execute stage
// is from FIRST - 4 to LAST: the bits of its value that differ from those of the time step before, over
// the cycle's two steps. Without the variable every step is dumped, and nothing counted.
//
// toggles.bin gets a cycle's counts, a byte per cell output in the order of pins.txt (pins.py), and
// cycles.txt a line: the cycle, the address in the execute stage or -1 where the stage holds no
// instruction, and how many of the cycle's two steps are counted. A window's first step is not: it has
// no step before it.
//
// So the window opens a cycle before the instruction at FIRST is in the execute stage. Where the instruction
// before it runs first, the stage holds that one's address, FIRST - 4. Where a jump leads to FIRST, the
// stage's address is FIRST a cycle before the instruction is there: the decode stage's address is set as
// the jump is taken, the instruction comes out of the cache later, and the execute stage takes the decode
// stage's address in every cycle it is not stalled.
//
// It stands before LiteX's litex_sim_tracer_dump (veril.cpp), which its simulation calls once per time
// step: the model is linked with --wrap=litex_sim_tracer_dump (vexsim-native).
#include <cstddef>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <vector>

#include "Vsim.h"
#include "Vsim___024root.h"

extern Vsim* g_sim;         // veril.cpp: the model
extern uint64_t main_time;  // veril.cpp: the time step's, in ps
extern "C" void __real_litex_sim_tracer_dump();

#define CPU(signal) g_sim->rootp->sim__DOT__cram_axi__DOT__u_netlist__DOT__VexRiscvAxi4__DOT__##signal
static const uint64_t CYCLE = 1250;  // ps: the clock period, two time steps
static const uint32_t BEFORE = 4;    // bytes: one instruction

// The cell outputs, where they are in the model's root. GCC takes offsetof of a class that is not of
// standard layout, as the root is.
struct Pin {
    uint32_t offset;
    uint8_t bytes, width;  // no bytes: a tie cell's output, which never changes
};
#pragma GCC diagnostic ignored "-Winvalid-offsetof"
#define PIN(variable, width) {offsetof(Vsim___024root, variable), sizeof(Vsim___024root::variable), width},
#define CONSTANT(width) {0, 0, width},
static const Pin pins[] = {
#include "pins.inc"
};
static const size_t PINS = sizeof(pins) / sizeof(pins[0]);

static uint64_t value(const char* root, const Pin& pin) {
    const char* const at = root + pin.offset;
    const uint64_t mask = ~0ull >> (64 - pin.width);
    switch (pin.bytes) {
    case 0: return 0;
    case 1: return *reinterpret_cast<const uint8_t*>(at) & mask;
    case 2: return *reinterpret_cast<const uint16_t*>(at) & mask;
    case 4: return *reinterpret_cast<const uint32_t*>(at) & mask;
    default: return *reinterpret_cast<const uint64_t*>(at) & mask;
    }
}

static uint32_t first, last;
static std::vector<uint64_t> before(PINS);  // each pin's value in the step sampled last
static std::vector<uint8_t> toggles(PINS);  // each pin's in the cycle so far
static FILE *toggles_file, *cycles_file;
static bool sampled;                  // whether a step was sampled since the window opened
static uint64_t sampled_at, cycle;    // the time of that step; the cycle counted, if `steps` >= 0
static int32_t address;
static int steps = -1;

static void end_cycle() {
    if (steps < 0) return;
    fwrite(toggles.data(), 1, toggles.size(), toggles_file);
    fprintf(cycles_file, "%llu %d %d\n", static_cast<unsigned long long>(cycle), address, steps);
    std::fill(toggles.begin(), toggles.end(), 0);
    steps = -1;
}

extern "C" void __wrap_litex_sim_tracer_dump() {
    static const char* const text = getenv("VEXSIM_TOGGLES");
    if (!text) return __real_litex_sim_tracer_dump();
    if (!toggles_file) {
        if (sscanf(text, "%x,%x", &first, &last) != 2 || first > last || first < BEFORE) {
            fprintf(stderr, "VEXSIM_TOGGLES=%s is not FIRST,LAST, two addresses in hex\n", text);
            exit(1);
        }
        toggles_file = fopen("toggles.bin", "wb");
        cycles_file = fopen("cycles.txt", "w");
        if (!toggles_file || !cycles_file) {
            perror("toggles.bin, cycles.txt");
            exit(1);
        }
    }
    const uint32_t pc = CPU(execute_PC);
    if (pc - (first - BEFORE) > last - (first - BEFORE)) {
        end_cycle();
        sampled = false;
        return;
    }
    if (steps < 0 || main_time / CYCLE != cycle) {
        end_cycle();
        cycle = main_time / CYCLE;
        address = CPU(execute_arbitration_isValid) ? static_cast<int32_t>(pc) : -1;
        steps = 0;
    }
    const bool count = sampled && main_time == sampled_at + CYCLE / 2;
    const char* const root = reinterpret_cast<const char*>(g_sim->rootp);
    for (size_t at = 0; at < PINS; ++at) {
        const uint64_t now = value(root, pins[at]);
        if (count) toggles[at] += __builtin_popcountll(now ^ before[at]);
        before[at] = now;
    }
    steps += count;
    sampled = true;
    sampled_at = main_time;
}
