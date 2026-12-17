// One submitted frame and two serial PrepareGameData observations.
#pragma once
#include "message_frame.hpp"
#include <cstring>
#include <filesystem>
#include <fstream>
#include <locale>

namespace oni::reference {
class FrameProbeRecorder {
    using SolidInfo = std::array<std::int32_t, 2>;
    static_assert(sizeof(SolidInfo) == 8);
    std::array<std::int32_t, 2> counts_{};
    std::array<std::vector<SolidInfo>, 2> batches_;
    std::size_t next_ = 0;
    bool solid_;

    static std::ofstream create(const std::filesystem::path& path) {
        std::ofstream out;
        out.exceptions(std::ios::failbit | std::ios::badbit);
        out.imbue(std::locale::classic());
        out.open(path, std::ios::out | std::ios::noreplace);
        return out;
    }

public:
    explicit FrameProbeRecorder(bool solid) : solid_(solid) {}

    // x86_64 reference GameDataUpdate, Pack=4. The caller guarantees the
    // readable prefix and the lifetime of any referenced records until return.
    std::size_t required_prefix() const {
        return solid_ ? 112 : sizeof(std::int32_t);
    }

    void record_update(const void* update, std::size_t readable) {
        static_assert(sizeof(void*) == 8);
        capture::check(update, "reference PrepareGameData returned null");
        capture::check(readable >= required_prefix(),
                       "short PrepareGameData prefix");
        std::int32_t processed;
        std::memcpy(&processed, update, sizeof(processed));
        if (!solid_) return record(processed);

        const auto* bytes = static_cast<const unsigned char*>(update);
        std::int32_t count;
        const void* records;
        std::memcpy(&count, bytes + 100, sizeof(count));
        std::memcpy(&records, bytes + 104, sizeof(records));
        record(processed, count, records);
    }

    void record(std::int32_t processed) {
        capture::check(!solid_, "expected SolidInfo batch");
        capture::check(next_ < counts_.size(), "too many fetches");
        capture::check(processed >= 0, "negative processed frame count");
        counts_[next_++] = processed;
    }

    // records points to count native i32 pairs in the reference ABI, possibly unaligned.
    void record(std::int32_t processed, std::int32_t count, const void* records) {
        capture::check(solid_, "unexpected SolidInfo batch");
        capture::check(next_ < counts_.size(), "too many fetches");
        capture::check(processed >= 0, "negative processed frame count");
        capture::check(count >= 0 && static_cast<std::size_t>(count) <=
                       capture::max_payload / sizeof(SolidInfo), "invalid solid event count");
        capture::check(!count || records, "missing solid events");
        auto& batch = batches_[next_];
        batch.resize(count);
        if (count) std::memcpy(batch.data(), records, batch.size() * sizeof(SolidInfo));
        counts_[next_++] = processed;
    }

    void write(const std::filesystem::path& directory) const {
        capture::check(next_ == counts_.size(), "expected two fetches");
        auto report = create(directory / "frame-probe.json");
        if (solid_) {
            auto out = create(directory / "solid-events.json");
            out << "[";
            for (std::size_t i = 0; i < batches_.size(); ++i) {
                out << (i ? ",[" : "[");
                for (std::size_t j = 0; j < batches_[i].size(); ++j) {
                    const auto [cell, solid] = batches_[i][j];
                    out << (j ? ",{" : "{") << "\"cell_idx\":" << cell << ",\"solid\":" << solid << "}";
                }
                out << "]";
            }
            out << "]\n";
            out.close();
        }
        report << "{\"submitted_frames\":1,\"num_frames_processed\":["
               << counts_.front() << ',' << counts_.back() << "]}\n";
        report.close();
    }
};
} // namespace oni::reference
