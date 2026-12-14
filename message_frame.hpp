// Offline transport for one adapter-normalized message. All lengths are little endian.
#pragma once
#include <array>
#include <cstdint>
#include <istream>
#include <ostream>
#include <span>
#include <stdexcept>
#include <string_view>
#include <vector>
#include <zlib.h>

namespace oni::capture {
using Bytes = std::vector<std::uint8_t>;
using View = std::span<const std::uint8_t>;
constexpr std::uint32_t max_payload = 64 * 1024 * 1024;
constexpr std::uint32_t max_references = 1024;

struct Message {
    std::uint32_t type;
    Bytes body;
    std::vector<Bytes> references;
};

inline void check(bool ok, const char* message) {
    if (!ok) throw std::runtime_error(message);
}

inline std::array<std::uint8_t, 4> little_endian(std::uint32_t value) {
    return {std::uint8_t(value), std::uint8_t(value >> 8),
            std::uint8_t(value >> 16), std::uint8_t(value >> 24)};
}

// The adapter supplies pointer-free canonical body bytes and ordered pointee spans.
// No borrowed storage is retained when this call returns.
inline std::uint32_t record_message(std::ostream& out, std::uint32_t type, View body,
                           std::span<const View> references) {
    check(references.size() <= max_references, "too many references");
    std::size_t total = body.size();
    check(total <= max_payload, "message too large");
    for (auto ref : references) {
        check(ref.size() <= max_payload - total, "message too large");
        total += ref.size();
    }
    std::uint32_t crc = 0;
    auto write = [&](View bytes) {
        if (bytes.empty()) return;
        out.write(reinterpret_cast<const char*>(bytes.data()), bytes.size());
        check(bool(out), "message write failed");
        crc = crc32(crc, bytes.data(), bytes.size());
    };
    out.write("ONIMSG01", 8);
    write(little_endian(type));
    write(little_endian(references.size()));
    auto blob = [&](View bytes) {
        write(little_endian(bytes.size()));
        write(bytes);
    };
    blob(body);
    for (auto ref : references) blob(ref);
    const auto frame_crc = crc;
    write(little_endian(frame_crc));
    return frame_crc;
}

// Consumes exactly one frame. The enclosing trace owns ordering and completeness.
inline Message read_message(std::istream& in, std::uint32_t* frame_crc = nullptr) {
    std::array<char, 8> magic{};
    in.read(magic.data(), magic.size());
    check(in && std::string_view(magic.data(), magic.size()) == "ONIMSG01", "bad message header");
    std::uint32_t crc = 0;
    auto read = [&](std::span<std::uint8_t> bytes) {
        if (bytes.empty()) return;
        in.read(reinterpret_cast<char*>(bytes.data()), bytes.size());
        check(bool(in), "truncated message");
        crc = crc32(crc, bytes.data(), bytes.size());
    };
    auto word = [&]() -> std::uint32_t {
        std::array<std::uint8_t, 4> b{};
        read(b);
        return std::uint32_t(b[0]) | (std::uint32_t(b[1]) << 8)
            | (std::uint32_t(b[2]) << 16) | (std::uint32_t(b[3]) << 24);
    };
    Message message{word(), {}, {}};
    const auto count = word();
    check(count <= max_references, "too many references");
    auto remaining = max_payload;
    auto blob = [&]() {
        const auto size = word();
        check(size <= remaining, "message too large");
        remaining -= size;
        Bytes bytes(size);
        read(bytes);
        return bytes;
    };
    message.body = blob();
    for (std::uint32_t i = 0; i < count; ++i) message.references.push_back(blob());
    const auto expected = crc;
    check(word() == expected, "message checksum mismatch");
    if (frame_crc) *frame_crc = expected;
    return message;
}
} // namespace oni::capture
