#include "message_frame.hpp"
#include <cstdio>
#include <sstream>
#include <string>

using namespace oni::capture;

int main() try {
    Bytes body{42, 0}, buffer{0, 255, 128};
    std::array<View, 3> refs{buffer, View{}, View(buffer).subspan(1)};
    std::stringstream trace;
    record_message(trace, 17, body, refs);
    const auto frame = trace.str();
    body[0] = 7;
    buffer[1] = 2;
    record_message(trace, 17, body, refs);
    const auto first = read_message(trace);
    check(first.type == 17 && first.body == Bytes{42, 0} &&
          first.references == std::vector<Bytes>{{0, 255, 128}, {}, {255, 128}},
          "lost original message bytes");
    const auto second = read_message(trace);
    check(second.type == 17 && second.body == body &&
          second.references == std::vector<Bytes>{buffer, {}, {2, 128}} &&
          trace.peek() == std::char_traits<char>::eof(), "lost frame boundary");

    auto rejects = [](const std::string& data) {
        std::istringstream in(data);
        try { read_message(in); }
        catch (const std::runtime_error&) { return; }
        throw std::runtime_error("accepted malformed message");
    };
    for (std::size_t n = 0; n < frame.size(); ++n) rejects(frame.substr(0, n));
    for (std::size_t i = 0; i < frame.size(); ++i) {
        auto changed = frame;
        changed[i] ^= 1;
        rejects(changed);
    }
    for (auto offset : {12, 16, 22}) {
        auto oversized = frame;
        oversized.replace(offset, 4, 4, char(0xff));
        rejects(oversized);
    }
    return 0;
} catch (const std::exception& error) {
    std::fprintf(stderr, "%s\n", error.what());
    return 1;
}
