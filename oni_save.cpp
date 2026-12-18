#include "simsave.hpp"
#include "cell_recorder.hpp"
#include <bit>
#include <charconv>
#include <cmath>
#include <iomanip>
#include <algorithm>
#include <array>
#include <cstdint>
#include <cstring>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <limits>
#include <span>
#include <stdexcept>
#include <string_view>
#include <vector>
#include <zlib.h>

using namespace oni::simsave;

struct Cursor {
    View data;
    size_t pos = 0;
    View take(size_t n) {
        check(n <= data.size() - pos, "truncated section");
        auto result = data.subspan(pos, n);
        pos += n;
        return result;
    }
    U32 word() { return little(take(4), 0); }
    void string() { take(word()); }
    void type(int depth = 0) {
        check(depth < 64, "nested type limit");
        auto flags = take(1)[0];
        auto code = flags & 63;
        if (code == 0 || code == 13) string();
        int children = flags & 128 ? take(1)[0] : int(code == 17);
        for (int i = 0; i < children; ++i) type(depth+1);
    }
    void templates() {
        auto count = word();
        for (U32 i = 0; i < count; ++i) {
            string();
            auto fields = word();
            auto properties = word();
            for (uint64_t j = 0; j < uint64_t(fields) + properties; ++j) {
                string();
                type();
            }
        }
    }
};
Bytes inflate_body(View input) {
    z_stream stream{};
    check(inflateInit(&stream) == Z_OK, "zlib init failed");
    struct Cleanup { z_stream* s; ~Cleanup() { inflateEnd(s); } } cleanup{&stream};
    stream.next_in = const_cast<Bytef*>(input.data());
    stream.avail_in = static_cast<uInt>(input.size());
    Bytes out;
    std::array<unsigned char, 65536> chunk;
    int status;
    do {
        stream.next_out = chunk.data();
        stream.avail_out = chunk.size();
        status = inflate(&stream, Z_NO_FLUSH);
        check(status == Z_OK || status == Z_STREAM_END, "invalid compressed body");
        auto produced = chunk.size() - stream.avail_out;
        check(produced <= max_bytes - out.size(), "body size limit");
        out.insert(out.end(), chunk.begin(), chunk.begin() + produced);
    } while (status != Z_STREAM_END);
    check(stream.avail_in == 0, "unexpected trailing compressed data");
    return out;
}
Save read_save(const char* path) {
    auto data = read_file(path);
    Cursor c{data};
    Save s{};
    s.build = c.word();
    auto header_size = c.word();
    auto header_version = c.word();
    check(header_version <= 1, "unknown outer header version");
    auto compressed = header_version ? c.word() : 0;
    check(compressed <= 1, "invalid compression flag");
    c.take(header_size);
    c.templates();
    View body = c.data.subspan(c.pos);
    s.body = compressed ? inflate_body(body) : Bytes(body.begin(), body.end());
    std::string_view bytes(reinterpret_cast<const char*>(s.body.data()), s.body.size());
    check(bytes.starts_with(std::string_view("\x05\0\0\0world",9)), "missing world section");
    constexpr std::string_view magic("SIMSAVE\0", 8);
    for (auto p = bytes.find(magic); p != bytes.npos; p = bytes.find(magic, p+1)) {
        if (p < 4 || bytes.size()-p < 29) continue;
        auto len = little(s.body,p-4);
        if (len < 29 || len > bytes.size()-p || bytes.size()-p-len < 12 ||
            bytes.substr(p+len,4) != "KSAV") continue;
        check(!s.length, "ambiguous sim block");
        s.start = p;
        s.length = len;
        s.version = little(s.body,p+8);
        s.width = little(s.body,p+12);
        s.height = little(s.body,p+16);
        s.major = little(s.body,p+len+4);
        s.minor = little(s.body,p+len+8);
    }
    check(s.length && s.width && s.height, "no bounded simulation block");
    return s;
}
void describe_offset(const Save& s, size_t offset) {
    if (!v15(s) || offset < 29) return;
    size_t n = size_t(s.width)*s.height;
    size_t p = offset-29;
    size_t stride = 16;
    const char* const cell[] = {"element_hash","temperature","mass","radiation"};
    const char* const disease[] = {"disease_hash","disease_count"};
    const char* const wall[] = {"wall_element","wall_mass","wall_temperature"};
    const char* const* labels = cell;
    if (p >= 24*n) { p -= 24*n; stride = 12; labels = wall; }
    else if (p >= 16*n) { p -= 16*n; stride = 8; labels = disease; }
    auto index = p/stride;
    std::cout << ",\"padded_x\":" << index%s.width << ",\"padded_y\":" << index/s.width
              << ",\"field\":\"" << labels[(p%stride)/4] << "\"";
}
struct Field {
    std::string_view name;
    size_t section, stride, offset;
    bool floating = true;
};
constexpr Field temperature_field{"temperature", 0, 16, 4};
constexpr Field grid_fields[] = {
    {"element_hash", 0, 16, 0, false}, {"disease_hash", 16, 8, 0, false},
    {"wall_element", 24, 12, 0, false},
    temperature_field, {"mass", 0, 16, 8}, {"radiation", 0, 16, 12},
    {"disease_count", 16, 8, 4, false}, {"wall_mass", 24, 12, 4}, {"wall_temperature", 24, 12, 8}
};

constexpr auto numeric_fields = std::span(grid_fields).subspan<3>();

// Synthetic grid sessions wrap each operation in a checksummed ONIMSG01 frame.
using oni::capture::CellOp;

void record_cell_session(std::span<char*> args) {
    const bool events = !args.empty() && std::string_view(args.front()) == "--events";
    if (events) args = args.subspan(1);
    oni::capture::CellRecorder recorder(std::cout, events);
    for (size_t i = 0; i < args.size(); ++i) {
        std::string_view token(args[i]);
        if (token == "input") {
            check(++i < args.size(), "missing temperature message file");
            std::ifstream in(args[i], std::ios::binary);
            auto msg = oni::capture::read_message(in);
            check(msg.type == 2 && msg.body.size() == 12 && msg.references.empty(),
                  "invalid temperature message");
            check(in.peek() == std::char_traits<char>::eof() && !in.bad(), "trailing message data");
            recorder.temperature(little(msg.body, 0), little(msg.body, 4), little(msg.body, 8));
        } else if (token == "advance") {
            recorder.advance();
        } else {
            check(token == "publish", "expected input FILE, advance or publish");
            recorder.publish();
        }
    }
    recorder.finish();
}

template<class Apply, class Publish>
void replay_cell_session(std::istream& in, Apply apply, Publish publish) {
    U32 sequence = 0, step = 0;
    bool published = false;
    std::vector<Bytes> pending;
    for (;;) {
        auto msg = oni::capture::read_message(in);
        check(msg.references.empty() && little(msg.body, 0) == sequence++, "invalid cell sequence");
        if (CellOp(msg.type) == CellOp::input) {
            check(msg.body.size() == 16, "invalid cell input");
            pending.push_back(std::move(msg.body));
            continue;
        }
        check(msg.body.size() == 4, "invalid cell control");
        switch (CellOp(msg.type)) {
        case CellOp::advance:
            for (const auto& body : pending) apply(View(body).subspan(4));
            pending.clear();
            ++step;
            break;
        case CellOp::publish:
            publish(step);
            published = true;
            break;
        case CellOp::finish:
            check(pending.empty() && published, "unfinished cell session");
            check(in.peek() == std::char_traits<char>::eof() && !in.bad(), "trailing session data");
            return;
        default: throw std::runtime_error("unknown cell operation");
        }
    }
}

// Raw v15 arrays are comparable only at the same padded dimensions and origin.
std::string_view grid_mismatch(const Save& a, const Save& b) {
    if (a.width != b.width || a.height != b.height) return "dimensions";
    if (little(a.body, 20) != little(b.body, 20) || little(a.body, 24) != little(b.body, 24))
        return "origin";
    return {};
}

int write_grid_diff(const Save& a, const Save& b) {
    const size_t count = size_t(a.width) * a.height;
    std::array<size_t, std::size(grid_fields)> changes{};
    size_t affected = 0, inside = 0;
    size_t first_inside = count;
    const size_t interior = a.width > 2 && a.height > 2 ? size_t(a.width - 2) * (a.height - 2) : 0;
    size_t min_x = a.width, min_y = a.height, max_x = 0, max_y = 0;
    for (size_t cell = 0; cell < count; ++cell) {
        bool changed = false;
        for (size_t k = 0; k < changes.size(); ++k) {
            const Field& field = grid_fields[k];
            const size_t offset = 29 + count*field.section + cell*field.stride + field.offset;
            if (little(a.body, offset) != little(b.body, offset)) {
                ++changes[k];
                changed = true;
            }
        }
        if (changed) {
            ++affected;
            const size_t x = cell % a.width, y = cell / a.width;
            if (x > 0 && y > 0 && x + 1 < a.width && y + 1 < a.height) {
                if (!inside) first_inside = cell;
                ++inside;
            }
            min_x = std::min(min_x, x);
            min_y = std::min(min_y, y);
            max_x = std::max(max_x, x);
            max_y = std::max(max_y, y);
        }
    }
    std::cout << R"({"status":")" << (affected ? "different" : "equal") << R"(","cells":)" << count
              << R"(,"affected_cells":)" << affected
              << R"(,"perimeter":{"cells":)" << count - interior
              << R"(,"affected_cells":)" << affected - inside
              << R"(},"interior":{"cells":)" << interior
              << R"(,"affected_cells":)" << inside << R"(,"first_padded_cell":)";
    if (inside)
        std::cout << R"({"x":)" << first_inside % a.width << R"(,"y":)" << first_inside / a.width << '}';
    else
        std::cout << "null";
    std::cout << R"(},"changed_by_field":{)";
    for (size_t k = 0; k < changes.size(); ++k) {
        if (k) std::cout << ',';
        std::cout << '"' << grid_fields[k].name << "\":" << changes[k];
    }
    std::cout << R"(},"padded_bounds":)";
    if (affected)
        std::cout << R"({"min_x":)" << min_x << R"(,"min_y":)" << min_y
                  << R"(,"max_x":)" << max_x << R"(,"max_y":)" << max_y << '}';
    else
        std::cout << "null";
    std::cout << '}';
    return affected ? 1 : 0;
}

int grid_diff(const Save& a, const Save& b) {
    auto reason = grid_mismatch(a, b);
    check(reason != "dimensions", "grid dimensions differ");
    check(reason != "origin", "grid origins differ");
    int result = write_grid_diff(a, b);
    std::cout << '\n' << std::flush;
    check(bool(std::cout), "failed to write grid difference");
    return result;
}

// Raw v15 snapshots encode their dimensions before the variable-length arrays.
int compare_blocks(const Save& a, const Save& b, bool raw_snapshot = false) {
    auto x = a.blob(), y = b.blob();
    auto [left, right] = std::mismatch(x.begin(), x.end(), y.begin(), y.end());
    if (left == x.end() && right == y.end()) {
        std::cout << "{\"sim_block\":\"equal\"}\n";
        return 0;
    }
    check(left != x.end() && right != y.end(), "incompatible block lengths");
    const auto offset = size_t(left - x.begin());
    std::cout << "{\"sim_block\":\"different\",\"offset\":" << offset
              << ",\"expected_byte\":" << unsigned(*left) << ",\"actual_byte\":" << unsigned(*right);
    describe_offset(a, offset);
    if (raw_snapshot) {
        std::cout << R"(,"grid":)";
        if (auto reason = grid_mismatch(a, b); !reason.empty())
            std::cout << R"({"status":"unaligned","reason":")" << reason << R"("})";
        else
            write_grid_diff(a, b);
    }
    std::cout << "}\n";
    return 1;
}

// Fields in the padded, row-major SIMSAVE v15 grid.
void initial_snapshot(const char* path, std::string_view session_hash, const char* message_path = nullptr, bool session = false) {
    check(session_hash.size() == 64 && session_hash.find_first_not_of("0123456789abcdef") ==
          session_hash.npos, "invalid session SHA-256");
    auto grid = read_initial_grid(path);
    auto each_field = [&](auto write) {
        for (size_t i = 0; i < std::size(grid_fields); ++i) {
            if (i) std::cout << ',';
            std::cout << '"' << grid_fields[i].name << "\":";
            write(grid_fields[i]);
        }
    };
    std::ifstream input;
    bool events_enabled = false;
    if (message_path) {
        input.open(message_path, std::ios::binary);
        check(bool(input), "cannot open message input");
        if (session) {
            std::array<char,8> magic{};
            input.read(magic.data(), magic.size());
            const std::string_view format(magic.data(), magic.size());
            events_enabled = format == "ONICELL2";
            check(input && (events_enabled || format == "ONICELL1"), "invalid cell session");
        }
    }
    struct TemperatureWrite { U32 x, y, bits; };
    std::vector<TemperatureWrite> events;
    std::cout << R"({"format":"oni-grid-v2","source":"synthetic","backend":"oni-save","build":"SIMSAVE-v15","case":")"
              << (message_path ? "local-temperature-replay" : "initial-padded-grid") << R"(","input_sha256":")"
              << session_hash << R"(","events":)"
              << (events_enabled ? R"({"temperature_write":{"x":"int","y":"int","temperature":"f32bits"}})" : "{}")
              << R"(,"worlds":{"padded":[)" << grid.width << ','
              << grid.height << R"(]},"fields":{)";
    each_field([](const Field& field) { std::cout << (field.floating ? "\"f32bits\"" : "\"int\""); });
    std::cout << "}}\n";
    U32 publication = 0;
    auto publish = [&](unsigned step) {
        std::cout << R"({"publication":)" << ++publication << R"(,"step":)" << step
                  << R"(,"events":[)";
        for (size_t i = 0; i < events.size(); ++i) {
            const auto& event = events[i];
            if (i) std::cout << ',';
            std::cout << R"({"type":"temperature_write","payload":{"x":)" << event.x << R"(,"y":)" << event.y
                      << R"(,"temperature":")" << std::hex << std::setw(8) << std::setfill('0')
                      << event.bits << std::dec << R"("}})";
        }
        events.clear();
        std::cout << R"(],"worlds":{"padded":{)";
        size_t count = size_t(grid.width) * grid.height;
        each_field([&](const Field& field) {
            std::cout << '[';
            for (size_t i = 0; i < count; ++i) {
                if (i) std::cout << ',';
                auto bits = little(grid.body, 29 + count*field.section + i*field.stride + field.offset);
                if (field.floating)
                    std::cout << '"' << std::hex << std::setw(8) << std::setfill('0') << bits << std::dec << '"';
                else if (field.name == "disease_count") std::cout << std::bit_cast<std::int32_t>(bits);
                else std::cout << bits;
            }
            std::cout << ']';
        });
        std::cout << "}}}\n" << std::flush;
    };
    auto apply = [&](View body) {
        auto x = little(body, 0), y = little(body, 4);
        check(x < grid.width && y < grid.height, "cell coordinates out of bounds");
        const auto offset = 29 + (size_t(y)*grid.width + x)*temperature_field.stride + temperature_field.offset;
        std::copy_n(body.begin()+8, 4, grid.body.begin()+offset);
        if (events_enabled) events.push_back({x, y, little(body, 8)});
    };
    if (!session) publish(0);
    if (message_path) {
        if (session) {
            replay_cell_session(input, apply, publish);
            check(events.empty(), "unpublished temperature events");
        } else {
            auto message = oni::capture::read_message(input);
            check(input.peek() == std::char_traits<char>::eof() && !input.bad(), "trailing message data");
            check(message.type == 2 && message.body.size() == 12 && message.references.empty(),
                  "invalid synthetic temperature message");
            apply(message.body);
            publish(1);
        }
    }
    check(bool(std::cout), "failed to write snapshot");
}

template<class T>
T nonnegative(std::string_view arg) {
    T value{};
    auto [end, error] = std::from_chars(arg.data(), arg.data()+arg.size(), value);
    check(error == std::errc{} && end == arg.data()+arg.size() && std::isfinite(value) && value >= 0,
          "expected a finite nonnegative number");
    return value;
}

struct Query {
    std::string_view field;
    double minimum = 0, maximum = std::numeric_limits<double>::infinity();
    size_t limit = 20;
    bool include_equal = false;
};
Query parse_query(int argc, char** argv) {
    Query q;
    for (int i = 4; i < argc; ++i) {
        std::string_view key = argv[i];
        if (key == "--include-equal") {
            q.include_equal = true;
            continue;
        }
        check(++i < argc, "missing option value");
        std::string_view value = argv[i];
        if (key == "--field") q.field = value;
        else if (key == "--min") q.minimum = nonnegative<double>(value);
        else if (key == "--max") q.maximum = nonnegative<double>(value);
        else if (key == "--limit") q.limit = nonnegative<size_t>(value);
        else throw std::runtime_error("unknown query option");
    }
    check(q.minimum <= q.maximum, "min exceeds max");
    return q;
}

int compare_field(const Save& a, const Save& b, const Query& q) {
    auto it = std::ranges::find(numeric_fields, q.field, &Field::name);
    check(it != std::end(numeric_fields), "select a numeric field with --field");
    const Field& field = *it;
    size_t n = size_t(a.width)*a.height;
    bool old = a.version == 14 && a.build == 587362 && a.major == 7 && a.minor == 33 &&
               uint64_t(a.width)*a.height == (a.length-29)/28 && (a.length-29)%28 == 0;
    check(v15(a) || (old && field.section == 0), "unverified layout for selected field");
    auto left = a.blob(), right = b.blob();
    check(little(left,20) == little(right,20) && little(left,24) == little(right,24),
          "grid origins differ");
    size_t finite = 0, equal = 0, matched = 0, shown = 0, above = 0, bit_changes = 0;
    double largest = 0;
    auto number = [&](U32 bits) -> double {
        if (field.name == "disease_count") return std::bit_cast<std::int32_t>(bits);
        return std::bit_cast<float>(bits);
    };
    std::cout << std::setprecision(17) << "{\"field\":\"" << field.name << "\",\"rows\":[";
    for (size_t i = 0; i < n; ++i) {
        auto offset = 29 + field.section*n + i*field.stride + field.offset;
        auto lb = little(left,offset), rb = little(right,offset);
        bit_changes += lb != rb;
        auto x = number(lb), y = number(rb);
        if (!std::isfinite(x) || !std::isfinite(y)) continue;
        ++finite;
        double delta = y-x, distance = std::abs(delta);
        equal += distance == 0;
        largest = std::max(largest, distance);
        above += distance > q.maximum;
        if ((!q.include_equal && distance == 0) || distance < q.minimum || distance > q.maximum) continue;
        ++matched;
        if (shown >= q.limit) continue;
        if (shown++) std::cout << ',';
        std::cout << "{\"padded_x\":" << i%a.width << ",\"padded_y\":" << i/a.width
                  << ",\"a\":" << x << ",\"b\":" << y << ",\"delta\":" << delta
                  << ",\"abs_delta\":" << distance << '}';
    }
    std::cout << "],\"total\":" << n << ",\"numeric_equal\":" << equal
              << ",\"numeric_changed\":" << finite-equal << ",\"nonfinite_pairs\":" << n-finite
              << ",\"bit_changed\":" << bit_changes << ",\"matched\":" << matched
              << ",\"above_max\":" << above << ",\"max_abs_all_finite\":";
    if (finite) std::cout << largest;
    else std::cout << "null";
    std::cout << "}\n";
    return 0;
}
int main(int argc, char** argv) try {
    if (argc == 4 && std::string_view(argv[1]) == "snapshot-diff")
        return compare_blocks(read_initial_grid(argv[2]), read_initial_grid(argv[3]), true);
    if (argc == 4 && std::string_view(argv[1]) == "grid-diff")
        return grid_diff(read_initial_grid(argv[2]), read_initial_grid(argv[3]));
    if (argc >= 3 && std::string_view(argv[1]) == "record-cell-session") {
        record_cell_session({argv + 2, size_t(argc - 2)});
        return 0;
    }
    if (argc == 5 && std::string_view(argv[1]) == "replay-cell-session") {
        initial_snapshot(argv[2], argv[3], argv[4], true);
        return 0;
    }
    if (argc == 5 && std::string_view(argv[1]) == "record-temperature") {
        Bytes body;
        for (int i = 2; i < 5; ++i) {
            U32 value{};
            std::string_view arg(argv[i]);
            int base = i == 4 ? 16 : 10;
            auto [end, error] = std::from_chars(arg.data(), arg.data()+arg.size(), value, base);
            check(error == std::errc{} && end == arg.data()+arg.size() &&
                  (i != 4 || arg.size() == 8), "expected X Y and eight hexadecimal temperature bits");
            auto bytes = oni::capture::little_endian(value);
            body.insert(body.end(), bytes.begin(), bytes.end());
        }
        oni::capture::record_message(std::cout, 2, body, {});
        std::cout.flush();
        check(bool(std::cout), "message write failed");
        return 0;
    }
    if (argc == 5 && std::string_view(argv[1]) == "replay-cell") {
        initial_snapshot(argv[2], argv[3], argv[4]);
        return 0;
    }
    if (argc == 4 && std::string_view(argv[1]) == "initial-snapshot") {
        initial_snapshot(argv[2], argv[3]);
        return 0;
    }
    bool inspect = argc == 3 && std::string_view(argv[1]) == "inspect";
    bool extract = argc == 3 && std::string_view(argv[1]) == "extract-sim";
    bool diff = argc == 4 && std::string_view(argv[1]) == "diff";
    bool query = argc >= 4 && std::string_view(argv[1]) == "query";
    check(inspect || extract || diff || query, "usage: oni-save snapshot-diff A.simsave B.simsave | oni-save grid-diff A.simsave B.simsave | oni-save initial-snapshot SIMSAVE SESSION_SHA256 | oni-save inspect FILE | oni-save extract-sim FILE | oni-save diff A B | oni-save query A B --field NAME [--min D] [--max D] [--limit N] [--include-equal]");
    auto a = read_save(argv[2]);
    if (extract) {
        auto blob = a.blob();
        std::cout.write(reinterpret_cast<const char*>(blob.data()), blob.size()).flush();
        check(bool(std::cout), "failed to write simulation block");
        return 0;
    }
    if (inspect) {
        std::cout << "{\"build\":" << a.build << ",\"save_major\":" << a.major
                  << ",\"save_minor\":" << a.minor << ",\"sim_version\":" << a.version
                  << ",\"width\":" << a.width << ",\"height\":" << a.height
                  << ",\"sim_bytes\":" << a.length << "}\n";
        return 0;
    }
    auto b = read_save(argv[3]);
    check(a.build == b.build && a.major == b.major && a.minor == b.minor &&
          a.version == b.version && a.width == b.width && a.height == b.height &&
          a.length == b.length, "incompatible save layouts");
    if (query) return compare_field(a, b, parse_query(argc, argv));
    return compare_blocks(a, b);
} catch (const std::exception& error) {
    std::cerr << error.what() << '\n';
    return 2;
}
