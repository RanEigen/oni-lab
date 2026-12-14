#include "fixture.hpp"
#include "message_frame.hpp"
#include <fstream>
#include <iostream>
#include <limits>
#include <deque>

using namespace oni::capture;

constexpr std::uint32_t null_offset = std::numeric_limits<std::uint32_t>::max();

std::uint32_t capture_input(std::ostream& out, FixtureInput input) {
    std::uint32_t offset = null_offset;
    if (input.selected) {
        for (std::uint32_t i = 0; i < input.length; ++i)
            if (input.selected == input.buffer + i) { offset = i; break; }
        check(offset != null_offset, "selected pointer outside buffer");
    }
    const std::array<View, 1> refs{View(input.buffer, input.length)};
    auto crc = record_message(out, 1, little_endian(offset), refs);
    fixture_input(input);
    return crc;
}

std::uint32_t decode_word(View body) {
    check(body.size() == 4, "expected one word");
    std::uint32_t value = 0;
    for (unsigned i = 0; i < 4; ++i) value |= std::uint32_t(body[i]) << (8*i);
    return value;
}

void submit(const Message& owned) {
    check(owned.type == 1 && owned.body.size() == 4 && owned.references.size() == 1,
          "invalid fixture layout");
    auto offset = decode_word(owned.body);
    const auto& buffer = owned.references[0];
    check(offset == null_offset || offset < buffer.size(), "invalid selected offset");
    fixture_input({buffer.data(), static_cast<std::uint32_t>(buffer.size()),
                   offset == null_offset ? nullptr : buffer.data() + offset});
}

void add_crc(std::uint32_t& session, std::uint32_t frame) {
    auto bytes = little_endian(frame);
    session = crc32(session, bytes.data(), bytes.size());
}

enum Control : std::uint32_t { advance = 2, publish, finish };

void record_session(std::ostream& out, bool batch) {
    out.write("ONIPTR01", 8);
    std::uint32_t checksum = 0;
    auto observe = [&] {
        auto state = fixture_publish();
        add_crc(checksum, record_message(out, publish, little_endian(state), {}));
        std::cout << state << '\n';
    };
    auto step = [&] {
        add_crc(checksum, record_message(out, advance, {}, {}));
        fixture_advance();
    };
    std::array<std::uint8_t, 3> bytes{4, 9, 2};
    observe();
    add_crc(checksum, capture_input(out, {bytes.data(), 3, &bytes[1]}));
    std::array<std::uint8_t, 3> second{1, 2, 3};
    if (batch)
        add_crc(checksum, capture_input(out, {second.data(), 3, nullptr}));
    observe(); // No consumption yet.
    step();
    observe();
    observe(); // Same step, separate publication.
    bytes = {1, 2, 3};
    add_crc(checksum, capture_input(out, {bytes.data(), 3, nullptr}));
    step();
    add_crc(checksum, capture_input(out, {bytes.data(), 3, bytes.data()}));
    step();
    observe();
    record_message(out, finish, little_endian(checksum), {});
}

void replay_session(std::istream& in) {
    std::array<char,8> header{};
    in.read(header.data(), header.size());
    check(in && std::string_view(header.data(), header.size()) == "ONIPTR01", "invalid fixture session");
    std::deque<Message> borrowed;
    std::uint32_t checksum = 0;
    std::size_t publications = 0, step = 0;
    for (;;) {
        std::uint32_t frame_crc;
        auto msg = read_message(in, &frame_crc);
        if (msg.type != finish) add_crc(checksum, frame_crc);
        if (msg.type == 1) {
            submit(borrowed.emplace_back(std::move(msg)));
            continue;
        }
        check(msg.references.empty(), "unexpected control references");
        switch (msg.type) {
        case advance:
            check(msg.body.empty(), "invalid advance");
            fixture_advance();
            borrowed.clear(); // Advance has consumed every borrowed buffer in this batch.
            ++step;
            break;
        case publish: {
            ++publications;
            auto expected = decode_word(msg.body), actual = fixture_publish();
            if (actual != expected)
                throw std::runtime_error("publication " + std::to_string(publications) + " step " +
                    std::to_string(step) + ": expected " + std::to_string(expected) +
                    ", replayed " + std::to_string(actual));
            std::cout << actual << '\n';
            break;
        }
        case finish:
            check(borrowed.empty() && publications && decode_word(msg.body) == checksum, "invalid session footer");
            check(in.peek() == std::char_traits<char>::eof() && !in.bad(), "trailing fixture data");
            return;
        default: throw std::runtime_error("unknown fixture operation");
        }
    }
}

int main(int argc, char** argv) try {
    check(argc == 3, "expected record|replay FILE");
    const std::string_view mode(argv[1]);
    if (mode == "record-session" || mode == "record-batch") {
        std::ofstream out(argv[2], std::ios::binary);
        record_session(out, mode == "record-batch");
        out.close();
        check(bool(out), "capture write failed");
    } else if (mode == "replay-session") {
        std::ifstream in(argv[2], std::ios::binary);
        replay_session(in);
    } else if (mode == "record") {
        std::ofstream out(argv[2], std::ios::binary);
        auto record = [&](FixtureInput input) {
            capture_input(out, input);
            std::cout << fixture_advance() << '\n';
        };
        std::array<std::uint8_t, 3> bytes{4, 9, 2};
        record({bytes.data(), 3, &bytes[1]});
        bytes = {1, 2, 3};
        record({bytes.data(), 3, nullptr});
        record({bytes.data(), 3, &bytes[0]});
        out.close();
        check(bool(out), "capture write failed");
    } else {
        check(std::string_view(argv[1]) == "replay", "unknown action");
        std::ifstream in(argv[2], std::ios::binary);
        for (unsigned i = 0; i < 3; ++i) {
            auto owned = read_message(in);
            submit(owned);
            std::cout << fixture_advance() << '\n';
        }
        check(in.peek() == std::char_traits<char>::eof() && !in.bad(), "trailing fixture data");
    }
    return 0;
} catch (const std::exception& e) {
    std::cerr << e.what() << '\n';
    return 2;
}
