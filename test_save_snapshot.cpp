#include "save_snapshot.hpp"
#include <array>
#include <iostream>
#include <sstream>
#include <string>

namespace {
std::array<signed char, 4> storage;
int length = storage.size();
int releases = 0;
bool available = true;

void require(bool condition) {
    if (!condition) throw std::logic_error("unexpected snapshot behavior");
}
signed char* begin(int* size, int x, int y) {
    require(x == -3 && y == 7);
    storage = {0, -1, 0, 42};
    *size = length;
    return available ? storage.data() : nullptr;
}
void end() {
    storage.fill(0);
    ++releases;
}
void capture(std::ostream& out) {
    oni::reference::write_save_snapshot(out, begin, end, -3, 7);
}
void expect_failure(std::ostream& out, int expected_releases) {
    try { capture(out); }
    catch (const std::runtime_error&) {
        require(releases == expected_releases);
        return;
    }
    throw std::logic_error("unexpected capture success");
}
}

int main() try {
    std::ostringstream out;
    capture(out);
    const std::string expected("\0\xff\0*", 4);
    require(releases == 1 && out.str() == expected && storage[1] == 0);

    length = -1;
    expect_failure(out, 2);
    available = false;
    length = 0;
    expect_failure(out, 2);
    require(out.str() == expected);

    available = true;
    length = storage.size();
    std::ostream failed(nullptr);
    expect_failure(failed, 3);
    struct Broken : std::streambuf {} broken;
    std::ostream sink(&broken);
    sink.exceptions(std::ios::badbit);
    expect_failure(sink, 4);
    return 0;
} catch (const std::exception& error) {
    std::cerr << error.what() << '\n';
    return 1;
}
