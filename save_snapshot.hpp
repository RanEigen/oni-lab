// Capture the transient SIM_BeginSave result from the Rust reference profile.
#pragma once
#include <ostream>
#include <stdexcept>

namespace oni::reference {
using BeginSave = signed char* (*)(int*, int, int);
using EndSave = void (*)();

// Caller has exclusive access to the initialized backend until this returns.
// Supply a binary stream. On failure discard any partially written output.
inline void write_save_snapshot(std::ostream& output, BeginSave begin, EndSave end,
                                int origin_x, int origin_y) {
    int size = 0;
    const auto* bytes = begin(&size, origin_x, origin_y);
    if (!bytes) throw std::runtime_error("SIM_BeginSave returned no buffer");
    struct Release {
        EndSave end;
        ~Release() { end(); }
    } release{end};
    if (size <= 0) throw std::runtime_error("invalid SIM_BeginSave size");
    output.write(reinterpret_cast<const char*>(bytes), size);
    if (!output) throw std::runtime_error("snapshot write failed");
}
} // namespace oni::reference
