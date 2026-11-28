// SPDX-License-Identifier: GPL-3.0-or-later
#[unsafe(no_mangle)]
pub extern "C" fn sensor_average(first: i32, second: i32) -> i32 {
    stats::average_milli(first, second)
}
