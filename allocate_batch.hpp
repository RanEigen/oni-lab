// Positive-count AllocateCells batches from the supplied Rust reference profile.
#pragma once
#include "message_frame.hpp"

namespace oni::reference {
constexpr std::int32_t allocate_cells = 1092408308;
constexpr std::int32_t allocate_stride = 10;

// One frame represents one HandleMessages call. ID and fixed stride identify
// this profile. The body owns all count * stride bytes, including both flags.
inline void record_allocate_batch(std::ostream& out, std::int32_t stride,
                                  std::int32_t count, capture::View payload) {
    capture::check(stride == allocate_stride && count > 0 &&
                   payload.size() % allocate_stride == 0 &&
                   payload.size() / allocate_stride == static_cast<std::size_t>(count),
                   "invalid AllocateCells batch dimensions");
    capture::record_message(out, allocate_cells, payload, {});
}

// The reference implementation reads the data during this call.
template<class HandleMessages>
void replay_allocate_batch(std::istream& in, HandleMessages handle_messages) {
    auto frame = capture::read_message(in);
    capture::check(frame.type == allocate_cells && frame.references.empty() &&
                   !frame.body.empty() && frame.body.size() % allocate_stride == 0,
                   "invalid AllocateCells batch frame");
    auto count = static_cast<std::int32_t>(frame.body.size() / allocate_stride);
    handle_messages(allocate_cells, allocate_stride, count,
                    reinterpret_cast<signed char*>(frame.body.data()));
}
} // namespace oni::reference
