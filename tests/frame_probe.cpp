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
    // Intentionally unaligned descriptor, reused by the next fetch.
    alignas(8) unsigned char storage[113]{};
    auto* update = storage + 1;
    rejects([&] { probe.record_update(nullptr, 112); });
    rejects([&] { probe.record_update(update, 111); });
    std::int32_t count = 2;
    const void* address = nullptr;
    std::memcpy(update + 100, &count, 4);
    std::memcpy(update + 104, &address, sizeof(address));
    rejects([&] { probe.record_update(update, 112); });
    address = buffer;
    std::memcpy(update + 104, &address, sizeof(address));
    probe.record_update(update, 112);
    buffer[0] = 99;
    rejects([&] { probe.write(argv[1]); });
    std::memset(update, 0, 112);
    std::int32_t processed = 1;
    std::memcpy(update, &processed, 4);
    probe.record_update(update, 112);
    rejects([&] { probe.record(2, 0, nullptr); });
    probe.write(argv[1]);
    rejects([&] { probe.write(argv[1]); });
    FrameProbeRecorder counters(false);
    rejects([&] { counters.record(0, 0, nullptr); });
    rejects([&] { counters.record_update(&processed, 3); });
    counters.record_update(&processed, sizeof(processed));
    counters.record_update(&processed, sizeof(processed));
    rejects([&] { counters.record(1); });
}
