// Independent synthetic caller linked to the same shared object used for replay.
#include "../room_calls.hpp"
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
    auto single = SIM_HandleMessage;
    if (mode == "early-fetch") single = [](int, int, signed char*) -> void* {
        throw std::logic_error("unexpected backend call");
    };
    if (mode == "mutate") single = [](int id, int size, signed char* bytes) -> void* {
        auto* result = SIM_HandleMessage(id, size, bytes);
        if (size) std::memset(bytes, 0xff, size);
        return result;
    };
    if (mode == "null-update") single = [](int id, int size, signed char* bytes) -> void* {
        return id == 1078620451 ? nullptr : SIM_HandleMessage(id, size, bytes);
    };
    if (mode == "reject-start") single = [](int id, int size, signed char* bytes) -> void* {
        return std::uint32_t(id) == 3363520610u ? nullptr : SIM_HandleMessage(id, size, bytes);
    };
    oni::reference::RoomCalls room(argv[1], SIM_HandleMessages, single);
    SIM_Initialize(nullptr);
    struct Session { ~Session() { SIM_Shutdown(); } };
    {
        Session session;
        using oni::capture::Bytes;
        if (mode == "early-fetch") room.message(1078620451, {});
        Bytes batch{3,0,0,0,2,0,0,0,1,0};
        room.messages(mode == "wrong-batch" ? 1 : 1092408308, 10, 1, batch);
        Bytes grid(29 + 36 * 5 * 4);
        std::memcpy(grid.data(), "SIMSAVE", 8);
        grid[8] = 15;
        grid[12] = 5;
        grid[16] = 4;
        grid[20] = 7;
        grid[24] = 3;
        if (mode == "truncated") grid.pop_back();
        room.message(std::bit_cast<int>(3622429126u), grid);
        Bytes start(4);
        if (mode != "skip-snapshot") room.snapshot(SIM_BeginSave, SIM_EndSave);
        if (mode == "bad-start") start[1] = 1;
        room.message(std::bit_cast<int>(3363520610u), start);
        Bytes regions(28);
        const auto elapsed = oni::capture::little_endian(std::bit_cast<std::uint32_t>(0.2f));
        std::memcpy(regions.data(), elapsed.data(), 4);
        room.message(std::bit_cast<int>(3519640899u), regions);
        for (int i = 0; i < (mode == "short" ? 1 : 2); ++i) {
            if (mode == "bad-fetch") room.message(1078620451, regions);
            room.message(1078620451, {}, mode == "short-update" ? 111 : 112);
        }
        if (mode == "ignored-error") {
            try { room.message(123, regions); }
            catch (const std::runtime_error&) {} // finish must still fail
        }
        if (mode == "post" || mode == "duplicate") room.post_fetch_snapshot(SIM_BeginSave, SIM_EndSave);
        if (mode == "duplicate") room.post_fetch_snapshot(SIM_BeginSave, SIM_EndSave);
        if (mode == "extra") room.message(1078620451, {});
    }
    room.finish();
    return 0;
} catch (const std::runtime_error&) {
    return 1;
}
