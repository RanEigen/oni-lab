#include "../frame_probe.hpp"
#include <limits>

template<class F>
void rejects(F action) {
    try { action(); }
    catch (const std::runtime_error&) { return; }
    throw std::logic_error("invalid observation accepted");
}

int main(int argc, char** argv) {
    if (argc != 2) return 2;
    using oni::reference::FrameProbeRecorder;
    FrameProbeRecorder probe(true);
    std::int32_t buffer[] = {7, 0, 7, 1};
    rejects([&] { probe.record(0); });
    rejects([&] { probe.record(-1, 0, nullptr); });
    rejects([&] { probe.record(0, -1, buffer); });
    rejects([&] { probe.record(0, std::numeric_limits<std::int32_t>::max(), buffer); });
    rejects([&] { probe.record(0, 1, nullptr); });
    probe.record(0, 2, buffer);
    buffer[0] = 99;
    rejects([&] { probe.write(argv[1]); });
    probe.record(1, 0, nullptr);
    rejects([&] { probe.record(2, 0, nullptr); });
    probe.write(argv[1]);
    rejects([&] { probe.write(argv[1]); });
    FrameProbeRecorder counters(false);
    rejects([&] { counters.record(0, 0, nullptr); });
}
