// Synchronous, opt-in call site for the one-frame reference profile.
#pragma once
#include "room_recorder.hpp"

namespace oni::reference {
class RoomCalls {
public:
    using Batch = void* (*)(int, int, int, signed char*);
    using Single = void* (*)(int, int, signed char*);
    using Payload = std::span<std::uint8_t>;

private:
    RoomRecorder recorder_;
    Batch batch_;
    Single single_;
    bool ready_ = true;

    // A rejected or throwing call must not leave a usable partial session.
    template<class Action>
    void* submit(Action action) {
        capture::check(ready_, "inactive room session");
        ready_ = false;
        void* result = action();
        ready_ = true;
        return result;
    }

public:
    RoomCalls(const std::filesystem::path& directory, Batch batch, Single single)
        : recorder_(directory), batch_(batch), single_(single) {
        capture::check(batch && single, "missing room handlers");
    }

    void* messages(int id, int stride, int count, Payload bytes) {
        return submit([&] {
            capture::check(id == allocate_cells, "unsupported room batch");
            recorder_.allocation(stride, count, bytes);
            auto* result = batch_(id, stride, count, reinterpret_cast<signed char*>(bytes.data()));
            capture::check(result, "reference allocation returned null");
            return result;
        });
    }

    // Capture input before the backend can modify it. PrepareGameData is the
    // only output-bearing call recorded here, and has no input payload.
    void* message(int id, Payload bytes, std::size_t readable = 112) {
        return submit([&] {
            constexpr int prepare = 1078620451;
            switch (std::bit_cast<std::uint32_t>(id)) {
            case 3622429126u: recorder_.load(bytes); break;
            case 3363520610u: recorder_.start(bytes); break;
            case new_frame_id: recorder_.frame(bytes); break;
            case prepare:
                capture::check(bytes.empty(), "unexpected PrepareGameData payload");
                return recorder_.prepare_update([&] { return single_(id, 0, nullptr); }, readable);
            default: throw std::runtime_error("unsupported room message");
            }
            auto* result = single_(id, static_cast<int>(bytes.size()),
                                   reinterpret_cast<signed char*>(bytes.data()));
            if (std::bit_cast<std::uint32_t>(id) != new_frame_id)
                capture::check(result, "reference Load or Start returned null");
            return result;
        });
    }

    void snapshot(BeginSave begin, EndSave end) {
        capture::check(ready_, "inactive room session");
        recorder_.snapshot(begin, end);
    }

    void post_fetch_snapshot(BeginSave begin, EndSave end) {
        capture::check(ready_, "inactive room session");
        recorder_.post_fetch_snapshot(begin, end);
    }

    void finish() {
        capture::check(ready_, "inactive room session");
        ready_ = false;
        recorder_.finish();
    }
};
} // namespace oni::reference
