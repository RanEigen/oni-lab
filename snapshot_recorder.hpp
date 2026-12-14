// Write one complete publication index for a single, serial capture session.
#pragma once
#include "save_snapshot.hpp"
#include <cstdint>
#include <filesystem>
#include <fstream>
#include <string>

namespace oni::reference {
class SnapshotRecorder {
    std::filesystem::path directory_;
    std::ofstream index_;
    std::uint64_t publications_ = 0;
    std::int64_t last_step_ = 0;

public:
    explicit SnapshotRecorder(const std::filesystem::path& directory)
        : directory_(std::filesystem::absolute(directory)) {
        if (!std::filesystem::create_directory(directory_))
            throw std::runtime_error("capture directory already exists");
        index_.exceptions(std::ios::badbit | std::ios::failbit);
        index_.open(directory_ / "index.partial", std::ios::binary);
        index_ << '[';
    }
    SnapshotRecorder(const SnapshotRecorder&) = delete;
    SnapshotRecorder& operator=(const SnapshotRecorder&) = delete;

    void publish(std::int64_t step, BeginSave begin, EndSave end, int x, int y) {
        if (!index_.is_open() || !index_)
            throw std::runtime_error("capture index unavailable");
        if (step < last_step_) throw std::runtime_error("invalid publication step");

        const auto number = std::to_string(publications_ + 1);
        const auto name = number + ".simsave";
        const auto pending = directory_ / "snapshot.partial";
        std::ofstream snapshot;
        snapshot.exceptions(std::ios::badbit | std::ios::failbit);
        snapshot.open(pending, std::ios::binary);
        write_save_snapshot(snapshot, begin, end, x, y);
        snapshot.close();
        std::filesystem::rename(pending, directory_ / name);
        index_ << (publications_ ? ",\n" : "\n") << "{\"publication\":" << number
               << ",\"step\":" << std::to_string(step) << ",\"snapshot\":\"" << name << "\"}";
        ++publications_;
        last_step_ = step;
    }

    void finish() {
        if (!publications_ || !index_.is_open() || !index_)
            throw std::runtime_error("no complete capture to finish");
        index_ << "\n]\n";
        index_.close();
        std::filesystem::rename(directory_ / "index.partial", directory_ / "index.json");
    }
};
} // namespace oni::reference
