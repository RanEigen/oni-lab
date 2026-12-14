#include "fixture.hpp"
#include <vector>

static std::vector<FixtureInput> pending;
static std::uint32_t state = 10;

extern "C" void fixture_input(FixtureInput input) {
    pending.push_back(input);  // This ABI borrows until advance returns.
}

extern "C" std::uint32_t fixture_advance() {
    std::uint32_t weight = 1;
    for (const auto& input : pending) {
        std::uint32_t contribution = 0;
        for (std::uint32_t i = 0; i < input.length; ++i) {
            contribution += input.buffer[i];
            if (input.selected == input.buffer + i)
                contribution += (i + 1) * 100 + *input.selected;
        }
        // Make FIFO order observable while preserving the one-input fixture results.
        state += weight++ * contribution;
    }
    pending.clear();
    return state;
}

extern "C" std::uint32_t fixture_publish() { return state; }
