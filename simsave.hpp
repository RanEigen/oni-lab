#pragma once
#include <cstdint>
#include <cstring>
#include <fstream>
#include <span>
#include <stdexcept>
#include <vector>

namespace oni::simsave {
using Bytes = std::vector<unsigned char>;
using View = std::span<const unsigned char>;
using U32 = std::uint32_t;
constexpr size_t max_bytes = 512ULL << 20;
inline void check(bool ok, const char* message) {
    if (!ok) throw std::runtime_error(message);
}
inline U32 little(View v, size_t p) {
    check(p <= v.size() && v.size() - p >= 4, "truncated integer");
    return U32(v[p]) | U32(v[p+1]) << 8 | U32(v[p+2]) << 16 | U32(v[p+3]) << 24;
}
struct Save {
    Bytes body;
    U32 build, version, width, height, major, minor;
    size_t start = 0, length = 0;
    View blob() const { return View(body).subspan(start, length); }
};
inline Bytes read_file(const char* path, size_t limit = max_bytes) {
    std::ifstream file(path, std::ios::binary | std::ios::ate);
    auto size = file.tellg();
    check(size >= 0 && uint64_t(size) <= limit, "unreadable or oversized file");
    Bytes data(static_cast<size_t>(size));
    file.seekg(0);
    check(bool(file.read(reinterpret_cast<char*>(data.data()), size)), "read failed");
    return data;
}
inline bool v15(const Save& s) {
    return s.version == 15 && (s.length-29)%36 == 0 &&
        uint64_t(s.width)*s.height == (s.length-29)/36;
}
inline Save read_initial_grid(const char* path) {
    Save grid{};
    grid.body = read_file(path);
    grid.length = grid.body.size();
    check(grid.length >= 29 && std::memcmp(grid.body.data(), "SIMSAVE\0", 8) == 0,
          "invalid SIMSAVE header");
    grid.version = little(grid.body, 8);
    grid.width = little(grid.body, 12);
    grid.height = little(grid.body, 16);
    check(grid.width && grid.height && v15(grid), "unsupported initialization grid layout");
    return grid;
}

} // namespace oni::simsave
