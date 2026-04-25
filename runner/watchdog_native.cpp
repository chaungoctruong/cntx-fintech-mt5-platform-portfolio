#include <chrono>
#include <cstdlib>
#include <iostream>
#include <string>
#include <thread>

int main(int argc, char** argv) {
    if (argc < 2) {
        std::cerr << "Usage: watchdog_native <command>" << std::endl;
        return 2;
    }

    std::string command = argv[1];
    int backoff_seconds = 5;

    while (true) {
        int exit_code = std::system(command.c_str());
        std::cerr << "[watchdog_native] child exited code=" << exit_code
                  << " restarting_in_sec=" << backoff_seconds << std::endl;
        std::this_thread::sleep_for(std::chrono::seconds(backoff_seconds));
    }

    return 0;
}
