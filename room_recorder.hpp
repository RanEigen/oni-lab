// Serial, one-frame capture for the reference room profile. One instance per session.
#pragma once
#include "allocate_batch.hpp"
#include "frame_probe.hpp"
#include "game_frame.hpp"
#include "simsave.hpp"
#include "snapshot_recorder.hpp"
#include <bit>

namespace oni::reference {
class RoomRecorder {
    enum class Stage { allocation, load, snapshot, start, frame, first, second, after_fetch, finish, closed };
    Stage stage_ = Stage::allocation;
    std::filesystem::path directory_;
    SnapshotRecorder snapshots_;
    FrameProbeRecorder probe_{true};
    int x_ = 0, y_ = 0;

    template<class Action>
    void step(Stage expected, Stage next, Action action) {
        const auto current = stage_;
        stage_ = Stage::closed; // A missing call or failed write invalidates the session.
        capture::check(current == expected, "unexpected room capture order");
        action();
        stage_ = next;
    }

    template<class Action>
    void fetch_step(Action action) {
        const bool first = stage_ == Stage::first;
        step(first ? Stage::first : Stage::second, first ? Stage::second : Stage::finish, action);
    }

    template<class Write>
    void save(const char* name, Write write) {
        std::ofstream out;
        out.exceptions(std::ios::badbit | std::ios::failbit);
        out.open(directory_ / name, std::ios::binary | std::ios::noreplace);
        write(out);
        out.close();
    }

public:
    explicit RoomRecorder(const std::filesystem::path& directory)
        : directory_(std::filesystem::absolute(directory)), snapshots_(directory_) {}

    void allocation(std::int32_t stride, std::int32_t count, capture::View bytes) {
        step(Stage::allocation, Stage::load, [&] {
            save("allocation.onimsg", [&](auto& out) { record_allocate_batch(out, stride, count, bytes); });
        });
    }

    void load(capture::View bytes) {
        step(Stage::load, Stage::snapshot, [&] {
            capture::check(bytes.size() <= simsave::max_bytes, "oversized Load");
            save("initial.simsave", [&](auto& out) {
                out.write(reinterpret_cast<const char*>(bytes.data()), bytes.size());
            });
            const auto grid = simsave::read_initial_grid((directory_ / "initial.simsave").c_str());
            x_ = std::bit_cast<std::int32_t>(simsave::little(grid.body, 20));
            y_ = std::bit_cast<std::int32_t>(simsave::little(grid.body, 24));
        });
    }

    // Calls BeginSave and EndSave itself, before Start, just as the replay driver does.
    void snapshot(BeginSave begin, EndSave end) {
        step(Stage::snapshot, Stage::start, [&] { snapshots_.publish(0, begin, end, x_, y_); });
    }

    void start(capture::View payload) {
        step(Stage::start, Stage::frame, [&] {
            capture::check(payload.size() == 4 && simsave::little(payload, 0) == 0,
                           "unsupported Start payload");
        });
    }

    void frame(capture::View regions) {
        step(Stage::frame, Stage::first, [&] {
            save("frame.onimsg", [&](auto& out) { record_game_frame(out, regions); });
        });
    }

    void fetch(std::int32_t processed, std::int32_t count, const void* records) {
        fetch_step([&] { probe_.record(processed, count, records); });
    }

    void fetch_update(const void* update, std::size_t readable) {
        fetch_step([&] { probe_.record_update(update, readable); });
    }

    // Check ordering before invoking the backend, then copy its borrowed result.
    template<class Prepare>
    void* prepare_update(Prepare prepare, std::size_t readable) {
        void* result = nullptr;
        fetch_step([&] {
            capture::check(readable >= probe_.required_prefix(), "short PrepareGameData prefix");
            result = prepare();
            probe_.record_update(result, readable);
        });
        return result;
    }

    // Step 1 counts submitted frames, not confirmed simulation ticks.
    void post_fetch_snapshot(BeginSave begin, EndSave end) {
        step(Stage::finish, Stage::after_fetch, [&] { snapshots_.publish(1, begin, end, x_, y_); });
    }

    void finish() {
        step(stage_ == Stage::after_fetch ? Stage::after_fetch : Stage::finish, Stage::closed, [&] {
            probe_.write(directory_);
            snapshots_.finish(); // Publish index.json last.
        });
    }
};
} // namespace oni::reference
