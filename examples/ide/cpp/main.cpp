// SPDX-License-Identifier: GPL-3.0-or-later
#include "sensor.hpp"
#include <iostream>

int main() {
    const auto average = sensor_average(18, 24);
    std::cout << average << " m°C\n";
    return average == readings::expected_average ? 0 : 1;
}
