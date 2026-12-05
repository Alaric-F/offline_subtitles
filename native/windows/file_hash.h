#pragma once

#include <filesystem>
#include <string>

// Hash one existing ordinary file using Windows CNG. The read handle excludes
// writers and deletion during hashing; no handle stays open while asking the user.
std::string file_sha256(const std::filesystem::path& path);
