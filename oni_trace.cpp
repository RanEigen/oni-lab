// Synthetic recording and replay. All integers on disk are little-endian.
#include "allocate_batch.hpp"
#include "game_frame.hpp"
#include <charconv>
#include "simsave.hpp"
#include <array>
#include <cstdint>
#include <fstream>
#include <iostream>
#include <stdexcept>
#include <string_view>
#include <vector>
#include <zlib.h>

using Word = std::uint32_t;
enum class Kind : Word { initialize = 1, input, advance, publish, finish, expected_marker };
using Record = std::array<Word, 4>; // sequence, kind, argument, auxiliary
using Wire = std::array<unsigned char, 16>;
constexpr std::string_view magic = "ONITEST1";

constexpr std::string_view session_magic = "ONISESS1";
constexpr std::string_view independent_session_magic = "ONISESS2";
constexpr std::string_view event_session_magic = "ONISESS3";
constexpr std::string_view context_session_magic = "ONISESS4";

// Bind each variable-length frame to its position in the outer record stream.
Word add_frame_crc(Word checksum, Word frame_crc) {
    const auto bytes = oni::capture::little_endian(frame_crc);
    return crc32(checksum, bytes.data(), bytes.size());
}

Wire encode(Record record) {
    Wire wire{};
    for (size_t i = 0; i < record.size(); ++i)
        for (unsigned j = 0; j < 4; ++j)
            wire[4*i+j] = static_cast<unsigned char>(record[i] >> (8*j));
    return wire;
}
Record decode(const Wire& wire) {
    Record record{};
    for (size_t i = 0; i < record.size(); ++i)
        for (unsigned j = 0; j < 4; ++j)
            record[i] |= Word(wire[4*i+j]) << (8*j);
    return record;
}
void require(bool ok, const char* why) {
    if (!ok) throw std::runtime_error(why);
}
Word context_crc(std::string_view context) {
    require(context.size() == 128 && context.find_first_not_of("0123456789abcdef") == context.npos,
            "invalid initialization fingerprints");
    return crc32(0, reinterpret_cast<const Bytef*>(context.data()), context.size());
}

void demo(std::ostream& out, std::string_view format, std::string_view context = {}) {
    out << format;
    const bool with_events = format == event_session_magic || format == context_session_magic;
    const bool independent = with_events || format == independent_session_magic;
    Word seq = 0, checksum = 0;
    if (format == context_session_magic) {
        checksum = context_crc(context);
        out << context;
    }
    auto append = [&](Kind kind, Word argument, Word auxiliary = 0) {
        auto wire = encode({seq++, Word(kind), argument, auxiliary});
        out.write(reinterpret_cast<const char*>(wire.data()), wire.size());
        checksum = crc32(checksum, wire.data(), wire.size());
    };
    append(Kind::initialize, 10);
    if (format != magic) {
        auto message = [&](std::uint8_t digit, oni::capture::View payload) {
            append(Kind::input, 0);
            const std::array<oni::capture::View, 1> refs{payload};
            auto crc = oni::capture::record_message(out, 1, {&digit, 1}, refs);
            checksum = add_frame_crc(checksum, crc);
        };
        const oni::capture::Bytes a{1, 2}, b{4};
        if (independent) append(Kind::publish, 1, 10);
        message(2, a);
        message(2, a);
        message(3, b);
        append(Kind::advance, 2);
        if (independent) {
            append(Kind::advance, 1);
            if (with_events) {
                append(Kind::expected_marker, 212);
                append(Kind::expected_marker, 212);
                append(Kind::expected_marker, 34);
            }
            append(Kind::publish, 2, 420686);
            append(Kind::publish, 3, 420686);
        } else {
            append(Kind::publish, 1, 420686);
        }
        message(2, a);
        append(Kind::advance, 1);
        if (with_events) append(Kind::expected_marker, 212);
        append(Kind::publish, independent ? 4 : 2, 420898);
    } else {
        append(Kind::input, 3);
        append(Kind::input, 3);
        append(Kind::advance, 2);
        append(Kind::publish, 1, 22);
        append(Kind::input, 4);
        append(Kind::advance, 1);
        append(Kind::publish, 2, 26);
    }
    append(Kind::finish, checksum);
    out.flush();
    require(bool(out), "write failed");
}
void replay(std::istream& in, bool emit_frames) {
    std::array<char,8> header{};
    in.read(header.data(),header.size());
    const std::string_view format(header.data(), header.size());
    const bool with_events = format == event_session_magic || format == context_session_magic;
    const bool independent = with_events || format == independent_session_magic;
    const bool session = independent || format == session_magic;
    require(session || format == magic, "unknown trace");
    Word seq = 0, checksum = 0, state = 0, pending = 0, publications = 0, inputs = 0;
    if (format == context_session_magic) {
        std::array<char, 128> context{};
        require(bool(in.read(context.data(), context.size())), "truncated initialization fingerprints");
        checksum = context_crc({context.data(), context.size()});
    }
    std::uint64_t step = 0;
    bool awaiting_publish = false, unadvanced_input = false;
    std::vector<Word> queued_markers, published_markers;
    std::size_t checked_markers = 0;
    auto event_error = [&] {
        return std::runtime_error("publication " + std::to_string(publications + 1) +
                                  " event index " + std::to_string(checked_markers) + ": marker mismatch");
    };
    Wire wire{};
    while (in.read(reinterpret_cast<char*>(wire.data()),wire.size())) {
        auto [number, type, arg, aux] = decode(wire);
        require(number == seq, "missing or reordered record");
        Kind kind{type};
        require((seq == 0) == (kind == Kind::initialize), "invalid initialization");
        require(!awaiting_publish || kind == Kind::publish, "missing publication");
        require(!checked_markers || kind == Kind::expected_marker || kind == Kind::publish,
                "expected publication after event list");
        require(kind == Kind::publish || aux == 0, "invalid reserved word");
        if (kind != Kind::finish)
            checksum = crc32(checksum, wire.data(), wire.size());
        switch (kind) {
        case Kind::initialize: state = arg; break;
        case Kind::input:
            if (session) {
                require(arg == 0, "invalid message record");
                Word frame_crc;
                auto message = oni::capture::read_message(in, &frame_crc);
                require(message.type == 1 && message.body.size() == 1 &&
                        message.references.size() == 1, "unknown synthetic message layout");
                Word value = message.body.front();
                for (auto byte : message.references.front()) value = value * 10 + byte;
                if (with_events) queued_markers.push_back(value);
                pending = pending * 31 + value;
                checksum = add_frame_crc(checksum, frame_crc);
            } else {
                pending += arg;
            }
            ++inputs;
            unadvanced_input = true;
            break;
        case Kind::advance:
            published_markers.insert(published_markers.end(), queued_markers.begin(), queued_markers.end());
            queued_markers.clear();
            ++step;
            state += arg*pending;
            pending = 0;
            unadvanced_input = false;
            awaiting_publish = !independent;
            break;
        case Kind::expected_marker:
            require(with_events, "unexpected marker record");
            if (checked_markers == published_markers.size() || arg != published_markers[checked_markers])
                throw event_error();
            ++checked_markers;
            break;
        case Kind::publish:
            if (checked_markers != published_markers.size()) throw event_error();
            require((independent || awaiting_publish) && arg == ++publications, "invalid publication boundary");
            if (aux != state)
                throw std::runtime_error("publication " + std::to_string(arg) +
                    ": expected " + std::to_string(aux) + ", replayed " + std::to_string(state));
            if (emit_frames) {
                std::cout << R"({"publication":)" << publications << R"(,"step":)" << step
                          << R"(,"worlds":{"main":{"state":[)" << state << R"(]}},"events":[)";
                for (std::size_t i = 0; i < published_markers.size(); ++i) {
                    if (i) std::cout << ',';
                    std::cout << R"({"type":"marker","payload":{"value":)" << published_markers[i] << "}}";
                }
                std::cout << "]}" << '\n';
            }
            checked_markers = 0;
            published_markers.clear();
            awaiting_publish = false;
            break;
        case Kind::finish:
            require(published_markers.empty() && !unadvanced_input && publications && checksum == arg, "invalid trace footer");
            require(in.peek() == std::char_traits<char>::eof() && !in.bad(), "trailing data or read error");
            if (!emit_frames)
                std::cout << "{\"source\":\"synthetic\",\"inputs\":" << inputs
                      << ",\"publications\":" << publications << ",\"final_state\":" << state << "}\n";
            return;
        default: throw std::runtime_error("unknown record type");
        }
        ++seq;
    }
    throw std::runtime_error("incomplete recording");
}
int main(int argc, char** argv) try {
    if (argc == 2 && std::string_view(argv[1]) == "demo") demo(std::cout, magic);
    else if (argc == 2 && std::string_view(argv[1]) == "session-demo") demo(std::cout, session_magic);
    else if (argc == 2 && std::string_view(argv[1]) == "boundary-demo") demo(std::cout, independent_session_magic);
    else if (argc == 2 && std::string_view(argv[1]) == "event-demo") demo(std::cout, event_session_magic);
    else if (argc == 3 && std::string_view(argv[1]) == "context-demo") demo(std::cout, context_session_magic, argv[2]);
    else if (argc == 4 && std::string_view(argv[1]) == "record-allocate-batch") {
        const std::string_view argument(argv[2]);
        std::int32_t count{};
        const auto [end, error] = std::from_chars(argument.data(), argument.data() + argument.size(), count);
        require(error == std::errc{} && end == argument.data() + argument.size() && count > 0,
                "expected positive allocation count");
        auto payload = oni::simsave::read_file(argv[3], oni::capture::max_payload);
        oni::reference::record_allocate_batch(std::cout, oni::reference::allocate_stride, count, payload);
        std::cout.flush();
        require(bool(std::cout), "write failed");
    }
    else if (argc == 3 && std::string_view(argv[1]) == "record-game-frame") {
        auto regions = oni::simsave::read_file(argv[2], oni::capture::max_payload);
        oni::reference::record_game_frame(std::cout, regions);
        std::cout.flush();
        require(bool(std::cout), "write failed");
    }
    else if (argc == 3 && (std::string_view(argv[1]) == "replay" || std::string_view(argv[1]) == "frames")) {
        std::ifstream input(argv[2],std::ios::binary);
        require(bool(input), "cannot open trace");
        replay(input, std::string_view(argv[1]) == "frames");
        std::cout.flush();
        require(bool(std::cout), "write failed");
    } else throw std::runtime_error("usage: oni-trace demo|session-demo|boundary-demo|event-demo > sample.trace | oni-trace context-demo BUILD_AND_SAVE_HEX | oni-trace record-allocate-batch COUNT PAYLOAD.bin > BATCH.onimsg | oni-trace record-game-frame REGIONS.bin > FRAME.onimsg | oni-trace replay|frames FILE");
    return 0;
} catch (const std::exception& e) {
    std::cerr << e.what() << '\n';
    return 2;
}
