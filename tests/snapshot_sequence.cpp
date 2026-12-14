#include "snapshot_recorder.hpp"
#include <array>
#include <cstdio>
#include <cstring>
#include <string_view>

namespace fs = std::filesystem;
std::array<signed char, 65> bytes;
bool available = true;
int temperature = 0;

signed char* begin(int* size, int, int) {
    if (!available) return nullptr;
    bytes.fill(0);
    std::memcpy(bytes.data(), "SIMSAVE", 7);
    bytes[8] = 15;
    bytes[12] = bytes[16] = 1;
    bytes[33] = static_cast<signed char>(temperature);
    *size = bytes.size();
    return bytes.data();
}
void end() { bytes.fill(-1); }

int main(int argc, char** argv) try {
    if (argc != 3) return 2;
    fs::path directory(argv[1]);
    oni::reference::SnapshotRecorder recorder(directory);
    recorder.publish(0, begin, end, 0, 0);
    available = false;
    try {
        recorder.publish(1, begin, end, 0, 0);
        return 3;
    } catch (const std::runtime_error&) {}
    if (fs::exists(directory / "2.simsave") || fs::exists(directory / "index.json")) return 4;
    if (std::string_view(argv[2]) == "abandon") return 0;
    available = true;
    recorder.publish(1, begin, end, 0, 0);
    temperature = std::string_view(argv[2]) == "changed" ? 2 : 1;
    recorder.publish(1, begin, end, 0, 0);
    recorder.finish();
    return 0;
} catch (const std::exception& e) {
    std::fprintf(stderr, "%s\n", e.what());
    return 1;
}
