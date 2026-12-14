// Replay one recorded AllocateCells batch using the supplied Rust ABI profile.
#include "allocate_batch.hpp"
#include "game_frame.hpp"
#include "simsave.hpp"
#include <algorithm>
#include <array>
#include <bit>
#include <optional>
#include "snapshot_recorder.hpp"
#include <dlfcn.h>
#include <iostream>
#include <memory>

template<class Function>
Function symbol(void* library, const char* name) {
    auto address = dlsym(library, name);
    if (!address) throw std::runtime_error(std::string("missing reference export: ") + name);
    return reinterpret_cast<Function>(address);
}

using HandleMessage = void* (*)(int, int, signed char*);

using oni::reference::new_frame_id;

oni::capture::Bytes frame_regions(const char* path) {
    if (!path) {
        oni::capture::Bytes region(oni::reference::region_size);
        const auto elapsed = oni::capture::little_endian(std::bit_cast<std::uint32_t>(0.2f));
        std::copy(elapsed.begin(), elapsed.end(), region.begin());
        return region;
    }
    std::ifstream input(path, std::ios::binary);
    if (!input) throw std::runtime_error("cannot open NewGameFrame recording");
    auto message = oni::capture::read_message(input);
    if (message.type != new_frame_id || !message.references.empty())
        throw std::runtime_error("invalid NewGameFrame layout");
    oni::reference::check_frame_regions(message.body);
    if (input.peek() != std::char_traits<char>::eof() || input.bad())
        throw std::runtime_error("expected exactly one NewGameFrame");
    return std::move(message.body);
}

// x86_64 Rust reference profile: GameDataUpdate is packed to 4 bytes.
using SolidInfo = std::array<std::int32_t, 2>;
using SolidFetches = std::array<std::vector<SolidInfo>, 2>;

void copy_solid_events(const void* update, std::vector<SolidInfo>& events) {
    static_assert(sizeof(void*) == 8 && sizeof(SolidInfo) == 8);
    const auto* header = static_cast<const unsigned char*>(update);
    std::int32_t count;
    const void* records;
    std::memcpy(&count, header + 100, sizeof(count));
    std::memcpy(&records, header + 104, sizeof(records));
    if (count < 0 || static_cast<std::size_t>(count) > oni::capture::max_payload / sizeof(SolidInfo))
        throw std::runtime_error("invalid solid event count");
    if (count && !records) throw std::runtime_error("missing solid events");
    events.resize(count);
    if (count) std::memcpy(events.data(), records, events.size() * sizeof(SolidInfo));
}

void write_solid_events(const std::filesystem::path& directory, const SolidFetches& fetches) {
    std::ofstream out;
    out.exceptions(std::ios::failbit | std::ios::badbit);
    out.open(directory / "solid-events.json");
    out << "[";
    for (std::size_t i = 0; i < fetches.size(); ++i) {
        out << (i ? ",[" : "[");
        for (std::size_t j = 0; j < fetches[i].size(); ++j) {
            const auto [cell, solid] = fetches[i][j];
            out << (j ? ",{" : "{") << "\"cell_idx\":" << cell << ",\"solid\":" << solid << "}";
        }
        out << "]";
    }
    out << "]\n";
    out.close();
}

// Copy each counter before the next fetch can reuse the same backing object.
std::array<std::int32_t, 2> probe_frame(HandleMessage handle, oni::capture::Bytes& regions,
                                       SolidFetches* events) {
    constexpr int prepare = 1078620451;
    handle(std::bit_cast<std::int32_t>(new_frame_id), static_cast<int>(regions.size()),
           reinterpret_cast<signed char*>(regions.data()));

    std::array<std::int32_t, 2> counts{};
    for (std::size_t i = 0; i < counts.size(); ++i) {
        auto& count = counts[i];
        auto* update = handle(prepare, 0, nullptr);
        if (!update) throw std::runtime_error("reference PrepareGameData returned null");
        std::memcpy(&count, update, sizeof(count));
        if (count < 0) throw std::runtime_error("negative processed frame count");
        if (events) copy_solid_events(update, (*events)[i]);
    }
    return counts;
}

int main(int argc, char** argv) try {
    using namespace oni::reference;
    const auto mode = argc >= 8 ? std::string_view(argv[7]) : std::string_view{};
    const bool solid = mode == "--probe-solid-events";
    const bool probe = (argc == 8 || argc == 9) && (mode == "--probe-frame" || solid);
    const bool start = (argc == 7 || probe) && std::string_view(argv[6]) == "--start";
    const bool load = (argc == 6 || start) && std::string_view(argv[4]) == "--load";
    if (argc != 4 && !load)
        throw std::runtime_error("usage: oni-reference-init LIBRARY BATCH NEW_DIRECTORY [--load INITIAL.simsave [--start [--probe-frame|--probe-solid-events [FRAME.onimsg]]]]");
    std::optional<oni::simsave::Save> initial;
    if (load) initial = oni::simsave::read_initial_grid(argv[5]);
    oni::capture::Bytes regions;
    if (probe) regions = frame_regions(argc == 9 ? argv[8] : nullptr);
    std::ifstream input(argv[2], std::ios::binary);
    if (!input) throw std::runtime_error("cannot open allocation batch");
    auto path = std::filesystem::absolute(argv[1]);
    std::unique_ptr<void, int (*)(void*)> library(dlopen(path.c_str(), RTLD_NOW | RTLD_LOCAL), dlclose);
    if (!library) throw std::runtime_error(dlerror());
    using GameMessageHandler = void (*)(int, void**);
    auto initialize = symbol<void (*)(GameMessageHandler)>(library.get(), "SIM_Initialize");
    auto shutdown = symbol<void (*)()>(library.get(), "SIM_Shutdown");
    auto handle = symbol<void* (*)(int, int, int, signed char*)>(library.get(), "SIM_HandleMessages");
    auto handle_message = load ? symbol<HandleMessage>(library.get(), "SIM_HandleMessage") : nullptr;
    auto begin = symbol<BeginSave>(library.get(), "SIM_BeginSave");
    auto end = symbol<EndSave>(library.get(), "SIM_EndSave");
    replay_allocate_batch(input, [&](int id, int stride, int count, signed char* bytes) {
        if (input.peek() != std::char_traits<char>::eof() || input.bad())
            throw std::runtime_error("expected exactly one allocation batch");
        std::optional<std::array<std::int32_t, 2>> counts;
        SolidFetches events;
        SnapshotRecorder recorder(argv[3]);
        {
            initialize(nullptr);
            struct Session {
                void (*shutdown)();
                ~Session() { shutdown(); }
            } session{shutdown};
            if (!handle(id, stride, count, bytes))
                throw std::runtime_error("reference allocation returned null");
            int origin_x = 0, origin_y = 0;
            if (initial) {
                auto& block = initial->body;
                origin_x = std::bit_cast<std::int32_t>(oni::simsave::little(block, 20));
                origin_y = std::bit_cast<std::int32_t>(oni::simsave::little(block, 24));
                constexpr auto load_id = std::bit_cast<std::int32_t>(std::uint32_t{3622429126});
                if (!handle_message(load_id, static_cast<int>(block.size()),
                                    reinterpret_cast<signed char*>(block.data())))
                    throw std::runtime_error("reference Load returned null");
            }
            recorder.publish(0, begin, end, origin_x, origin_y);
            if (start) {
                // Match the four-byte Start sample. The returned update belongs to the backend.
                constexpr auto start_id = std::bit_cast<std::int32_t>(std::uint32_t{3363520610});
                std::array<signed char, 4> payload{};
                if (!handle_message(start_id, payload.size(), payload.data()))
                    throw std::runtime_error("reference Start returned null");
                if (probe) counts = probe_frame(handle_message, regions, solid ? &events : nullptr);
            }
        }
        if (counts) {
            std::ofstream report;
            report.exceptions(std::ios::failbit | std::ios::badbit);
            report.open(std::filesystem::path(argv[3]) / "frame-probe.json");
            report << "{\"submitted_frames\":1,\"num_frames_processed\":["
                   << counts->front() << ',' << counts->back() << "]}\n";
            report.close();
        }
        if (solid) write_solid_events(argv[3], events);
        recorder.finish();
    });
    return 0;
} catch (const std::exception& error) {
    std::cerr << error.what() << '\n';
    return 2;
}
