// Capture one pointer-free NewGameFrame message in the Rust reference ABI.
#pragma once
#include "message_frame.hpp"

namespace oni::reference {
constexpr std::uint32_t new_frame_id = 3519640899u;
constexpr std::size_t region_size = 28;

inline void check_frame_regions(capture::View regions) {
    capture::check(!regions.empty() && regions.size() % region_size == 0,
                   "invalid NewGameFrame layout");
}

inline void record_game_frame(std::ostream& output, capture::View regions) {
    check_frame_regions(regions);
    capture::record_message(output, new_frame_id, regions, {});
}
} // namespace oni::reference
