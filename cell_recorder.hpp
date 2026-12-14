// Incremental writer for the synthetic ONICELL grid protocol.
#pragma once
#include "message_frame.hpp"
#include <algorithm>
#include <limits>

namespace oni::capture {
enum class CellOp : std::uint32_t { input = 2, advance, publish, finish };

class CellRecorder {
public:
    explicit CellRecorder(std::ostream& stream, bool events) : out(stream), with_events(events) {
        out.write(events ? "ONICELL2" : "ONICELL1", 8);
        check(bool(out), "cell session header write failed");
    }
    CellRecorder(const CellRecorder&) = delete;
    CellRecorder& operator=(const CellRecorder&) = delete;

    void temperature(std::uint32_t x, std::uint32_t y, std::uint32_t bits) {
        append(CellOp::input, std::array{x, y, bits});
        pending = true;
    }

    void advance() {
        append(CellOp::advance);
        unpublished_events |= with_events && pending;
        pending = false;
    }

    void publish() {
        append(CellOp::publish);
        unpublished_events = false;
        published = true;
    }

    void finish() {
        check(!pending && published && !unpublished_events, "unfinished cell session");
        append(CellOp::finish);
        closed = true;
        out.flush();
        check(bool(out), "cell session flush failed");
    }

private:
    void append(CellOp op, std::span<const std::uint32_t> payload = {}) {
        check(!closed, "cell recorder is closed");
        check(sequence <= std::numeric_limits<std::uint32_t>::max(), "cell sequence overflow");
        std::array<std::uint8_t, 16> body{};
        auto pos = std::ranges::copy(little_endian(static_cast<std::uint32_t>(sequence)), body.begin()).out;
        for (auto word : payload) pos = std::ranges::copy(little_endian(word), pos).out;
        // A partially written frame cannot be resumed, even if the caller clears the stream.
        closed = true;
        record_message(out, static_cast<std::uint32_t>(op), View(body.data(), pos - body.begin()), {});
        ++sequence;
        closed = false;
    }

    std::ostream& out;
    bool with_events;
    std::uint64_t sequence = 0;
    bool pending = false, published = false, unpublished_events = false, closed = false;
};
} // namespace oni::capture
