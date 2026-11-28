// SPDX-License-Identifier: GPL-3.0-or-later
#pragma once
#include <cstdint>

extern "C" std::int32_t sensor_average(std::int32_t first, std::int32_t second);

namespace readings {
inline constexpr std::int32_t expected_average = 21000;
}
