//! Snapshot macro preserving `dml_merge_golden__*` snapshot names.

macro_rules! assert_dml_merge_snapshot {
    ($name:expr, $value:expr $(,)?) => {
        insta::with_settings!({
            snapshot_path => "../snapshots",
            prepend_module_to_snapshot => false,
        }, {
            insta::assert_snapshot!(format!("dml_merge_golden__{}", $name), $value);
        });
    };
}
