// SPDX-License-Identifier: GPL-3.0-or-later
use crate::{
    Result,
    compile_args::{MAX_ENV_ENTRIES, RustcEnvironment},
    snapshot_compile,
};
use std::path::Path;

pub(crate) const ENV_RECORD: &str = "rpp-record-v3";
const ORDINARY_RECORD: &str = "rpp-record-v1";
pub(crate) const MAX_RECORD_BYTES: usize = 16 * 1024 * 1024;

pub(crate) struct CompileRecord<'a> {
    pub kind: &'a str,
    pub entry: &'a str,
    pub snapshot: Option<snapshot_compile::Snapshot>,
    pub environment: RustcEnvironment,
    pub args: &'a [String],
}

fn count(field: Option<&String>, maximum: usize) -> Result<usize> {
    field
        .filter(|s| !s.is_empty() && s.bytes().all(|b| b.is_ascii_digit()))
        .and_then(|s| s.parse::<usize>().ok())
        .filter(|n| *n > 0 && *n <= maximum)
        .ok_or_else(|| "invalid rpp-record-v3 field count".into())
}

fn valid_kind_entry(kind: &str, entry: &str) -> bool {
    matches!(kind, "bin" | "rlib" | "staticlib") && matches!(entry, "Rpp" | "CXX")
}

impl<'a> CompileRecord<'a> {
    pub(crate) fn read(data: &'a [String]) -> Result<Self> {
        let (snapshot, args, environment) = match data.first().map(String::as_str) {
            Some(ORDINARY_RECORD) if data.len() >= 4 => {
                (None, &data[3..], RustcEnvironment::default())
            }
            Some(snapshot_compile::RECORD) if data.len() >= 7 => (
                Some(snapshot_compile::Snapshot::from_record(&data[3..6])?),
                &data[6..],
                RustcEnvironment::default(),
            ),
            Some(ENV_RECORD) => Self::read_v3(data)?,
            _ => return Err("invalid compile record".into()),
        };
        Ok(Self {
            kind: &data[1],
            entry: &data[2],
            snapshot,
            environment,
            args,
        })
    }

    fn read_v3(
        data: &'a [String],
    ) -> Result<(
        Option<snapshot_compile::Snapshot>,
        &'a [String],
        RustcEnvironment,
    )> {
        let [_, kind, entry, variant, fields @ ..] = data else {
            return Err("truncated rpp-record-v3 header".into());
        };
        if !valid_kind_entry(kind, entry) {
            return Err("invalid rpp-record-v3 crate kind or entry language".into());
        }
        let (snapshot_fields, fields) = match (variant.as_str(), fields) {
            ("ordinary", fields) => (None, fields),
            ("snapshot", [directory, identity, original, fields @ ..])
                if Path::new(directory).is_absolute()
                    && Path::new(original).is_absolute()
                    && identity.len() == 64
                    && identity.bytes().all(|b| b.is_ascii_hexdigit()) =>
            {
                (Some(&data[4..7]), fields)
            }
            ("snapshot", _) => return Err("invalid rpp-record-v3 snapshot metadata".into()),
            _ => return Err("invalid rpp-record-v3 compilation variant".into()),
        };
        let env_count = count(fields.first(), MAX_ENV_ENTRIES)?;
        let env_entries = fields
            .get(1..=env_count)
            .ok_or("truncated rpp-record-v3 environment")?;
        let arg_count = count(fields.get(env_count + 1), fields.len())?;
        let args = &fields[env_count + 2..];
        if args.len() != arg_count {
            return Err("invalid rpp-record-v3 compiler argument count".into());
        }
        let environment = RustcEnvironment::parse(env_entries.iter().map(String::as_str))?;
        let snapshot = snapshot_fields
            .map(snapshot_compile::Snapshot::from_record)
            .transpose()?;
        Ok((snapshot, args, environment))
    }
}

pub(crate) fn write(
    kind: String,
    entry: String,
    snapshot: Option<&snapshot_compile::Snapshot>,
    args: Vec<String>,
    environment: &RustcEnvironment,
) -> Result<Vec<String>> {
    let mut data = if let Some(snapshot) = snapshot {
        snapshot.record(kind, entry)?
    } else {
        vec![ORDINARY_RECORD.into(), kind, entry]
    };
    let values = environment.values();
    if !values.is_empty() {
        if !valid_kind_entry(&data[1], &data[2]) {
            return Err("invalid rpp-record-v3 crate kind or entry language".into());
        }
        data[0] = ENV_RECORD.into();
        data.insert(
            3,
            if snapshot.is_some() {
                "snapshot"
            } else {
                "ordinary"
            }
            .into(),
        );
        data.push(values.len().to_string());
        data.extend(values.iter().map(|(key, value)| format!("{key}={value}")));
        data.push(args.len().to_string());
    }
    data.extend(args);
    if !values.is_empty() && data.iter().map(|s| s.len() + 1).sum::<usize>() > MAX_RECORD_BYTES {
        return Err("rpp-record-v3 exceeds the maximum record size".into());
    }
    Ok(data)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn v3_is_sorted_and_replays_original_argv() {
        let args = ["--cfg", "cfg_name", "--edition=2024", "main Ω.rs"].map(String::from);
        let record =
            |values| write("bin".into(), "Rpp".into(), None, args.to_vec(), &values).unwrap();
        let one = record(RustcEnvironment::parse(["Z=文=x ", "A="]).unwrap());
        let two = record(RustcEnvironment::parse(["A=", "Z=文=x "]).unwrap());
        assert_eq!(one, two);
        assert_eq!(
            &one[..8],
            [
                "rpp-record-v3",
                "bin",
                "Rpp",
                "ordinary",
                "2",
                "A=",
                "Z=文=x ",
                "4"
            ]
        );
        let decoded = CompileRecord::read(&one).unwrap();
        assert_eq!(decoded.args, args);
        assert_eq!(decoded.environment.values()["Z"], "文=x ");
        assert_eq!(decoded.environment.values()["A"], "");
        let legacy = record(RustcEnvironment::default());
        assert_eq!(&legacy[..3], ["rpp-record-v1", "bin", "Rpp"]);
        assert!(
            CompileRecord::read(&legacy)
                .unwrap()
                .environment
                .values()
                .is_empty()
        );
    }

    #[test]
    fn malformed_v3_records_fail_before_replay() {
        let valid = [
            "rpp-record-v3",
            "bin",
            "Rpp",
            "ordinary",
            "2",
            "A=",
            "B=x",
            "1",
            "main.rs",
        ];
        let rejected = |fields: &[&str]| {
            let data: Vec<_> = fields.iter().map(|s| s.to_string()).collect();
            assert!(CompileRecord::read(&data).is_err(), "{fields:?}");
        };
        for len in 0..valid.len() {
            rejected(&valid[..len]);
        }
        for (index, field) in [
            (0, "rpp-record-v4"),
            (1, "exe"),
            (2, ""),
            (3, "snapshot"),
            (4, "0"),
            (4, "-1"),
            (4, "1025"),
            (4, "9876543210123456789012"),
            (5, "bad key=x"),
            (6, "A=duplicate"),
            (6, "B=\0"),
            (7, "2"),
        ] {
            let mut bad = valid;
            bad[index] = field;
            rejected(&bad);
        }
        rejected(&[
            "rpp-record-v3",
            "bin",
            "Rpp",
            "snapshot",
            "/tree",
            "bad",
            "/original",
            "1",
            "A=",
            "1",
            "main.rs",
        ]);
    }
}
