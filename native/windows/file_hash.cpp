#include "file_hash.h"

#include <windows.h>
#include <bcrypt.h>
#include <array>
#include <stdexcept>
#include <system_error>
#include <vector>

namespace {
struct FileHandle {
    HANDLE value = INVALID_HANDLE_VALUE;
    ~FileHandle() { if (value != INVALID_HANDLE_VALUE) CloseHandle(value); }
};

struct HashHandles {
    BCRYPT_ALG_HANDLE algorithm = nullptr;
    BCRYPT_HASH_HANDLE hash = nullptr;
    ~HashHandles() {
        if (hash) BCryptDestroyHash(hash);
        if (algorithm) BCryptCloseAlgorithmProvider(algorithm, 0);
    }
};

void check_hash(NTSTATUS status) {
    if (status < 0)
        throw std::runtime_error("已有字幕的 SHA-256 计算失败（Windows CNG 错误码 " +
            std::to_string(static_cast<unsigned long>(status)) + "）。");
}

[[noreturn]] void file_error() {
    const DWORD code = GetLastError();
    throw std::system_error(static_cast<int>(code), std::system_category(),
        "无法读取已有字幕以确认覆盖（Windows 错误码 " + std::to_string(code) + "）");
}
} // namespace

std::string file_sha256(const std::filesystem::path& path) {
    FileHandle file{CreateFileW(path.c_str(), GENERIC_READ, FILE_SHARE_READ, nullptr,
        OPEN_EXISTING, FILE_FLAG_OPEN_REPARSE_POINT | FILE_FLAG_SEQUENTIAL_SCAN |
        FILE_FLAG_BACKUP_SEMANTICS, nullptr)};
    if (file.value == INVALID_HANDLE_VALUE) file_error();
    BY_HANDLE_FILE_INFORMATION information{};
    if (!GetFileInformationByHandle(file.value, &information)) file_error();
    if (GetFileType(file.value) != FILE_TYPE_DISK ||
        (information.dwFileAttributes & (FILE_ATTRIBUTE_DIRECTORY | FILE_ATTRIBUTE_REPARSE_POINT)))
        throw std::runtime_error("要覆盖的字幕必须是普通文件，不能是目录或链接。");

    // The backing object must outlive the hash handle.
    std::vector<unsigned char> object;
    HashHandles handles;
    check_hash(BCryptOpenAlgorithmProvider(&handles.algorithm, BCRYPT_SHA256_ALGORITHM, nullptr, 0));
    DWORD bytes = 0, object_size = 0;
    check_hash(BCryptGetProperty(handles.algorithm, BCRYPT_OBJECT_LENGTH,
        reinterpret_cast<PUCHAR>(&object_size), sizeof(object_size), &bytes, 0));
    object.resize(object_size);
    check_hash(BCryptCreateHash(handles.algorithm, &handles.hash, object.data(), object_size,
        nullptr, 0, 0));
    std::array<unsigned char, 64 * 1024> buffer{};
    for (;;) {
        DWORD received = 0;
        if (!ReadFile(file.value, buffer.data(), static_cast<DWORD>(buffer.size()), &received, nullptr)) file_error();
        if (!received) break;
        check_hash(BCryptHashData(handles.hash, buffer.data(), received, 0));
    }
    std::array<unsigned char, 32> digest{};
    check_hash(BCryptFinishHash(handles.hash, digest.data(), static_cast<ULONG>(digest.size()), 0));
    constexpr char hex[] = "0123456789abcdef";
    std::string result;
    result.reserve(digest.size() * 2);
    for (unsigned char value : digest) {
        result += hex[value >> 4];
        result += hex[value & 15];
    }
    return result;
}
