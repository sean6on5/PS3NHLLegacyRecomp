// The game's built-in roster (db/nhlng.db in the disc's cacheboot.big) as a roster save SYS-DATA,
// in NHL Legacy's roster save layout (legacy_roster_layout.h: a game-written roster save with its
// rows removed: tools\nhl15_roster_layout.py <nhl\build ... BLUS315400200\SYS-DATA> legacy_roster_layout.h).
// Not from a mod's exported roster: those can lack the DB's last 4 bytes (the closing checksum),
// which this layout needs (24-25Extras did).
//
// Why (2026-12-08, found on the NHL 14 port): the game adds pack teams / 32 teams / more leagues to
// a roster as it loads a roster SAVE (nhl_roster.cpp, nhl_t32_roster.cpp). With no roster save it
// plays nhlng.db untouched, so a player on their own roster who never saved one saw no pack
// leagues and no 32-team season. The launcher places this save then (installer.cpp
// ensure_stock_roster).
#pragma once
#include <cstdint>
#include <filesystem>
#include <string>
#include <vector>

// #378: also a mod's own USRDIR/db/nhlng.db, which the game reads but any roster save then replaces.
//
// nhlng_srcs: loose nhlng.db files, or cacheboot.big files holding one (first readable one is used).
// Returns "" or an error.
std::string stock_roster_save(const std::vector<std::filesystem::path>& nhlng_srcs, std::vector<uint8_t>& out);
