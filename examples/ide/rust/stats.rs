// SPDX-License-Identifier: GPL-3.0-or-later
pub const BUILD_CONFIGURATION: &str = env!("BUILD_CONFIGURATION");

pub fn average_milli(first: i32, second: i32) -> i32 {
    let sum = i64::from(first) + i64::from(second);
    let mean = (sum / 2) as i32;
    units::celsius_to_milli(mean)
}

#[cfg(sensor_debug)]
pub fn mode() -> &'static str { "debug" }

#[cfg(not(sensor_debug))]
pub fn mode() -> &'static str { "standard" }
