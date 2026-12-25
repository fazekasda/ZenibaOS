# Changes against littlefs-rust-core 732d038

A damaged volume must end in an error and never in a panic. A mounted volume
is used after failed writes, so it must hold no pointer to a dead stack frame.

| Change | Files | Why |
| --- | --- | --- |
| Every `panic!` of the `loop_limits` bounds returns `LFS_ERR_CORRUPT`, or ends its loop where the function returns no status | all files with a bound | Damaged volumes reach them, and a panic at mount would restart the badge for ever |
| The mount bound of 64 metadata pairs is the block count | `fs/mount.rs` | An intact volume with many folders exceeds 64 |
| The bound of `lfs_dir_traverse` is 2^24 steps, not 65,536 | `dir/traverse.rs` | A compaction of many small entries takes quadratic steps |
| `lfs_assert!` does nothing in every profile | `macros.rs` | As V1, which builds littlefs with `LFS2_NO_ASSERT` |
| `lfs_file_close_` removes the file from the open list even if the sync failed | `file/ops.rs` | As `lfs.c`. The list otherwise keeps a pointer into a dead stack frame |
| `lfs_dir_fetchmatch` ends the log at a `FROM` tag | `dir/fetch.rs` | No littlefs writes one to disk, and its data would be used as a pointer |
| `Cargo.toml` has `default = []`, and none of the development dependencies | `Cargo.toml` | The image has no allocator |
| `README.md` and `CHANGELOG.md` are not copied | | Not part of the build |
| The test module and its files are gone | `lib.rs`, `test/` | The upstream tests need a host and development dependencies |

The crate is built without the `alloc` feature. Each buffer is then lent by
the caller, and a file opened without one fails with `LFS_ERR_NOMEM`.
