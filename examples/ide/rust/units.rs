// SPDX-License-Identifier: GPL-3.0-or-later
pub fn celsius_to_milli(celsius: i32) -> i32 {
    celsius.saturating_mul(1_000)
}
