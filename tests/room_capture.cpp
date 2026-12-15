// Independent synthetic caller linked to the same shared object used for replay.
#include "../room_recorder.hpp"
#include <cstring>

extern "C" {
void SIM_Initialize(void (*)(int, void**));
void SIM_Shutdown();
void* SIM_HandleMessages(int, int, int, signed char*);
void* SIM_HandleMessage(int, int, signed char*);
signed char* SIM_BeginSave(int*, int, int);
void SIM_EndSave();
}

int main(int argc, char** argv) try {
    if (argc != 3) return 2;
    const std::string_view mode = argv[2];
    oni::reference::RoomRecorder room(argv[1]);
    SIM_Initialize(nullptr);
    struct Session { ~Session() { SIM_Shutdown(); } };
    {
        Session session;
        using oni::capture::Bytes;
        auto data = [](Bytes& v) { return reinterpret_cast<signed char*>(v.data()); };
        Bytes batch{3,0,0,0,2,0,0,0,1,0};
        room.allocation(10, 1, batch);
        if (!SIM_HandleMessages(1092408308, 10, 1, data(batch))) return 3;
        Bytes grid(29 + 36 * 5 * 4);
        std::memcpy(grid.data(), "SIMSAVE", 8);
        grid[8] = 15;
        grid[12] = 5;
        grid[16] = 4;
        grid[20] = 7;
        grid[24] = 3;
        if (mode == "truncated") grid.pop_back();
        room.load(grid);
        if (!SIM_HandleMessage(std::bit_cast<int>(3622429126u), grid.size(), data(grid))) return 3;
        Bytes start(4);
        if (mode != "skip-snapshot") room.snapshot(SIM_BeginSave, SIM_EndSave);
        if (mode == "bad-start") start[1] = 1;
        room.start(start);
        if (!SIM_HandleMessage(std::bit_cast<int>(3363520610u), 4, data(start))) return 3;
        Bytes regions(28);
        const auto elapsed = oni::capture::little_endian(std::bit_cast<std::uint32_t>(0.2f));
        std::memcpy(regions.data(), elapsed.data(), 4);
        room.frame(regions);
        SIM_HandleMessage(std::bit_cast<int>(3519640899u), regions.size(), data(regions));
        for (int i = 0; i < (mode == "short" ? 1 : 2); ++i) {
            auto* update = static_cast<unsigned char*>(SIM_HandleMessage(1078620451, 0, nullptr));
            if (!update) return 3;
            std::int32_t processed, count;
            const void* events;
            std::memcpy(&processed, update, 4);
            std::memcpy(&count, update + 100, 4);
            std::memcpy(&events, update + 104, sizeof(events));
            room.fetch(processed, count, events);
        }
        if (mode == "post" || mode == "duplicate") room.post_fetch_snapshot(SIM_BeginSave, SIM_EndSave);
        if (mode == "duplicate") room.post_fetch_snapshot(SIM_BeginSave, SIM_EndSave);
        if (mode == "extra") room.fetch(2, 0, nullptr);
    }
    room.finish();
    return 0;
} catch (const std::runtime_error&) {
    return 1;
}
