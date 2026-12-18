// Synthetic 1-byte dimension range with a marker that depends on every allocation.
#include <cstdint>
#include <cstring>
#include <cstdio>
#include <thread>
#include <string>
#include <vector>

namespace {
int width, height;
unsigned marker;
bool queued, heat_interior;
int fetches;
unsigned char update[112];
std::int32_t records[4];
bool active, loaded, released;
std::thread worker;
std::vector<signed char> block, state;
}
extern "C" {
void SIM_Initialize(void (*)(int, void**)) { active = true; }
void SIM_Shutdown() {
    if (worker.joinable()) {
        worker.join();
        std::puts("joined");
    }
    active = false;
}
void* SIM_HandleMessages(int id, int stride, int count, signed char* payload) {
    if (!active || id != 1092408308 || stride != 10) return nullptr;
    for (int n = 0; n < count; ++n, payload += stride) {
        width = payload[0];
        height = payload[4];
        if (width <= 0 || height <= 0) return nullptr;
#ifdef TEST_REFERENCE_BORDER
        width += 2;
        height += 2;
#endif
        marker = (marker * 31 + width * height) & 127;
    }
    return &marker;
}
void* SIM_HandleMessage(int id, int size, signed char* data) {
    if (std::uint32_t(id) == 3519640899u) {
        unsigned char expected[28]{0xcd, 0xcc, 0x4c, 0x3e};
        queued = worker.joinable() && size == 28 && !std::memcmp(data, expected, 28);
        // Synthetic contrast to the 0.2 s perimeter-only case.
        unsigned char quarter[28]{0, 0, 0x80, 0x3e};
        heat_interior = worker.joinable() && size == 28 && !std::memcmp(data, quarter, 28);
        queued = queued || heat_interior;
        if (worker.joinable() && size == 56) {
            std::string line = "regions=";
            constexpr char digits[] = "0123456789abcdef";
            for (int i = 0; i < size; ++i) {
                const auto byte = static_cast<unsigned char>(data[i]);
                line += digits[byte >> 4];
                line += digits[byte & 15];
            }
            std::puts(line.c_str());
            queued = true;
        }
        return nullptr;
    }
    if (id == 1078620451) {
        if (!queued || size || data) return nullptr;
#ifdef TEST_ZERO_PROCESSED
        std::memset(update, 0, 4);
#else
        std::memcpy(update, &fetches, 4);
#endif
        std::int32_t count = fetches ? 1 : 2;
        records[0] = fetches ? 9 : 7;
        records[1] = fetches ? 1 : 0;
        records[2] = 7;
        records[3] = 1;
        const auto* address = records;
        std::memcpy(update + 100, &count, 4);
        std::memcpy(update + 104, &address, sizeof(address));
        ++fetches;
        return update;
    }
    if (std::uint32_t(id) == 3363520610u) {
        if (!active || !loaded || !released || size != 4 || std::memcmp(data, "\0\0\0\0", 4))
            return nullptr;
#ifdef TEST_REJECT_START
        return nullptr;
#else
        worker = std::thread([] { std::puts("started"); });
        return &marker;
#endif
    }
    if (!active || !width || std::uint32_t(id) != 3622429126u ||
        size != 29 + 36 * width * height || data[12] != width || data[16] != height)
        return nullptr;
    block.assign(data, data + size);
    state = block;
    loaded = true;
    return &marker;
}
signed char* SIM_BeginSave(int* size, int x, int y) {
    if (!active || !width) return nullptr;
    if (worker.joinable()) {
        if (fetches != 2 || !released || state.size() <= 29) return nullptr;
        block = state;
        block[29] = 42;
        if (heat_interior && width > 2 && height > 2) {
            const float temperature = 301.0f;
            std::memcpy(block.data() + 29 + 16 * (width + 1) + 4, &temperature, 4);
        }
    }
    if (!block.empty()) {
        // The capture origin comes from BeginSave, independently of the Load bytes.
        std::memcpy(block.data() + 20, &x, 4);
        std::memcpy(block.data() + 24, &y, 4);
        *size = static_cast<int>(block.size());
        return block.data();
    }
    if (x || y) return nullptr;
    block.assign(29 + 36 * width * height, 0);
    std::memcpy(block.data(), "SIMSAVE", 7);
    block[8] = 15;
    block[12] = width;
    block[16] = height;
    block[29] = marker;
    *size = static_cast<int>(block.size());
    return block.data();
}
void SIM_EndSave() { block.clear(); released = true; }
}
