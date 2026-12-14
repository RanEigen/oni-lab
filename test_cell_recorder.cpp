#include "cell_recorder.hpp"
#include <iostream>
#include <sstream>

using namespace oni::capture;

template<class F>
void must_reject(F action) {
    try { action(); } catch (const std::runtime_error&) { return; }
    throw std::runtime_error("invalid recorder operation accepted");
}

int main(int argc, char**) try {
    std::ostringstream stream;
    CellRecorder recorder(stream, true);
    must_reject([&] { recorder.finish(); });
    recorder.publish();
    recorder.temperature(1, 0, 0x3f800000);
    recorder.publish();
    must_reject([&] { recorder.finish(); });
    recorder.advance();
    recorder.temperature(1, 0, 0x40000000);
    recorder.temperature(1, 0, 0x40000000);
    recorder.advance();
    must_reject([&] { recorder.finish(); });
    recorder.publish();
    recorder.publish();
    recorder.finish();
    const auto complete = stream.str();
    must_reject([&] { recorder.publish(); });
    must_reject([&] { recorder.finish(); });
    check(complete == stream.str(), "closed recorder wrote data");

    std::ostringstream broken;
    CellRecorder interrupted(broken, false);
    broken.setstate(std::ios::badbit);
    must_reject([&] { interrupted.publish(); });
    broken.clear();
    must_reject([&] { interrupted.publish(); });
    if (argc == 2) std::cout << complete;
    return 0;
} catch (const std::exception& e) {
    std::cerr << e.what() << '\n';
    return 1;
}
