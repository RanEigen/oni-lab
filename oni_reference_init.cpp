// Replay one recorded AllocateCells batch using the supplied Rust ABI profile.
#include "room_calls.hpp"
#include "game_frame.hpp"
#include "frame_probe.hpp"
#include "simsave.hpp"
#include <algorithm>
#include <array>
#include <bit>
#include <optional>
#include "snapshot_recorder.hpp"
#include <dlfcn.h>
#include <link.h>
#include <iostream>
#include <memory>

// dlsym(handle, ...) also searches dependencies. The recorded fingerprint
// covers the selected object only, so require its own entry points.
bool owns_export(void* library, void* address) {
    link_map* selected = nullptr;
    if (dlinfo(library, RTLD_DI_LINKMAP, &selected) != 0 || !selected) return false;
    Dl_info info{};
#ifdef __GLIBC__
    void* owner = nullptr;
    return dladdr1(address, &info, &owner, RTLD_DL_LINKMAP) != 0 && owner == selected;
#else
    return dladdr(address, &info) != 0 && info.dli_fname && selected->l_name &&
           std::filesystem::equivalent(info.dli_fname, selected->l_name);
#endif
}

template<class Function>
Function symbol(void* library, const char* name) {
    auto address = dlsym(library, name);
    if (!address) throw std::runtime_error(std::string("missing reference export: ") + name);
    if (!owns_export(library, address))
        throw std::runtime_error(std::string("foreign reference export: ") + name);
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

void probe_frame(HandleMessage handle, oni::capture::Bytes& regions,
                 oni::reference::FrameProbeRecorder& recorder) {
    constexpr int prepare = 1078620451;
    handle(std::bit_cast<std::int32_t>(new_frame_id), static_cast<int>(regions.size()),
           reinterpret_cast<signed char*>(regions.data()));
    // The native API returns no length. These are reference ABI assumptions.
    for (int i = 0; i < 2; ++i)
        recorder.record_update(handle(prepare, 0, nullptr), recorder.required_prefix());
}

struct Session {
    void (*shutdown)();
    ~Session() { shutdown(); }
};

int main(int argc, char** argv) try {
    using namespace oni::reference;
    const auto mode = argc >= 8 ? std::string_view(argv[7]) : std::string_view{};
    const bool capture_room = mode == "--capture-room" &&
        (argc == 9 || (argc == 10 && std::string_view(argv[9]) == "--post-fetch-snapshot"));
    const bool post_fetch = argc == 9 && mode == "--probe-solid-snapshot";
    const bool solid = post_fetch || mode == "--probe-solid-events";
    const bool probe = capture_room ||
        ((argc == 8 || argc == 9) && (mode == "--probe-frame" || solid));
    const bool start = (argc == 7 || probe) && std::string_view(argv[6]) == "--start";
    const bool load = (argc == 6 || start) && std::string_view(argv[4]) == "--load";
    if (argc != 4 && !load)
        throw std::runtime_error("usage: oni-reference-init LIBRARY BATCH NEW_DIRECTORY [--load INITIAL.simsave [--start [--probe-frame|--probe-solid-events [FRAME.onimsg]|--probe-solid-snapshot FRAME.onimsg|--capture-room FRAME.onimsg [--post-fetch-snapshot]]]]");
    std::optional<oni::simsave::Save> initial;
    if (load) initial = oni::simsave::read_initial_grid(argv[5]);
    oni::capture::Bytes regions;
    if (probe) regions = frame_regions(argc >= 9 ? argv[8] : nullptr);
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
        if (capture_room) {
            RoomCalls::Payload batch(reinterpret_cast<std::uint8_t*>(bytes),
                                     static_cast<std::size_t>(count) * stride);
            const auto last = batch.last(allocate_stride);
            if (initial->width <= 2 || initial->height <= 2 ||
                oni::simsave::little(last, 0) != initial->width - 2 ||
                oni::simsave::little(last, 4) != initial->height - 2)
                throw std::runtime_error("final AllocateCells dimensions disagree with initial grid");

            RoomCalls room(argv[3], handle, handle_message);
            std::array<std::uint8_t, 4> payload{};
            {
                initialize(nullptr);
                Session session{shutdown};
                room.messages(id, stride, count, batch);
                room.message(std::bit_cast<int>(3622429126u), initial->body);
                room.snapshot(begin, end);
                room.message(std::bit_cast<int>(3363520610u), payload);
                room.message(std::bit_cast<int>(new_frame_id), regions);
                for (int i = 0; i < 2; ++i) room.message(1078620451, {});
                if (argc == 10) room.post_fetch_snapshot(begin, end);
            }
            room.finish();
            return;
        }
        FrameProbeRecorder observations(solid);
        SnapshotRecorder recorder(argv[3]);
        {
            initialize(nullptr);
            Session session{shutdown};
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
                if (probe) probe_frame(handle_message, regions, observations);
                if (post_fetch) recorder.publish(1, begin, end, origin_x, origin_y);
            }
        }
        if (probe) observations.write(argv[3]);
        recorder.finish();
    });
    return 0;
} catch (const std::exception& error) {
    std::cerr << error.what() << '\n';
    return 2;
}
