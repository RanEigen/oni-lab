#include "allocate_batch.hpp"
#include <iostream>
#include <string_view>

int main(int argc, char** argv) try {
    using namespace oni;
    if (argc == 2 && std::string_view(argv[1]) == "record") {
        capture::Bytes data{2,0,0,0,2,0,0,0,0,0,3,0,0,0,3,0,0,0,0,0};
        reference::record_allocate_batch(std::cout, 10, 2, data);
        data[0] = 4;
        data[8] = 1;
        data[9] = 2;
        reference::record_allocate_batch(std::cout, 10, 1, capture::View(data).first(10));
    } else if (argc == 2 && std::string_view(argv[1]) == "replay") {
        while (std::cin.peek() != std::char_traits<char>::eof()) {
            reference::replay_allocate_batch(std::cin, [](int id, int stride, int count, signed char* data) {
                std::cout << id << ' ' << stride << ' ' << count;
                for (int i = 0; i < stride * count; ++i)
                    std::cout << ' ' << static_cast<unsigned>(static_cast<unsigned char>(data[i]));
                std::cout << '\n';
            });
        }
    } else return 1;
    return 0;
} catch (const std::exception& error) {
    std::cerr << error.what() << '\n';
    return 2;
}
