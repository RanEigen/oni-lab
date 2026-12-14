#pragma once
#include <cstdint>

// Synthetic ABI. selected is null or points into the length-byte buffer.
struct FixtureInput {
    const std::uint8_t* buffer;
    std::uint32_t length;
    const std::uint8_t* selected;
};

extern "C" void fixture_input(FixtureInput input);
extern "C" std::uint32_t fixture_advance();
extern "C" std::uint32_t fixture_publish();
