#include "../file_hash.h"

#include <windows.h>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <stdexcept>

namespace fs = std::filesystem;

void require(bool condition, const char* message) {
    if (!condition) throw std::runtime_error(message);
}

void write(const fs::path& path, const std::string& contents) {
    std::ofstream output(path, std::ios::binary | std::ios::trunc);
    output.exceptions(std::ios::badbit | std::ios::failbit);
    output << contents;
}

void require_rejected(const fs::path& path) {
    bool rejected = false;
    try { file_sha256(path); } catch (const std::exception&) { rejected = true; }
    require(rejected, "invalid or concurrently writable subtitle was accepted");
}

int main() {
    fs::path fixture;
    try {
        fixture = fs::temp_directory_path() / (L"OfflineSubtitles-hash-test-" +
            std::to_wstring(GetCurrentProcessId()) + L"-" + std::to_wstring(GetTickCount64()));
        require(fs::create_directory(fixture), "could not isolate hash test");
        const auto path = fixture / L"字幕 with spaces.srt";
        write(path, "");
        require(file_sha256(path) == "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
            "empty-file SHA-256 was incorrect");
        write(path, "abc");
        require(file_sha256(path) == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
            "abc SHA-256 was incorrect");
        write(path, std::string(1000000, 'a'));
        require(file_sha256(path) == "cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0",
            "streamed SHA-256 was incorrect");
        require_rejected(fixture / L"missing.srt");
        require_rejected(fixture);
        HANDLE writer = CreateFileW(path.c_str(), GENERIC_WRITE,
            FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, nullptr, OPEN_EXISTING, 0, nullptr);
        require(writer != INVALID_HANDLE_VALUE, "could not open writer fixture");
        try { require_rejected(path); }
        catch (...) { CloseHandle(writer); throw; }
        CloseHandle(writer);
        // File hashing must release its read handle before the user dialog.
        write(path, "abc");
        require(file_sha256(path) == "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad",
            "hash handle was not released or file contents were changed");
        require(fs::remove(path), "hash handle still prevented deletion");
        fs::remove(fixture);
        std::cout << "PASS Windows SHA-256 vectors, Unicode path, invalid files and writer sharing\n";
        return 0;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        std::error_code ignored;
        if (!fixture.empty()) fs::remove_all(fixture, ignored);
        return 1;
    }
}
