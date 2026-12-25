//! littlefs, the version of V1 (disk version 2.1), over a [`Device`] of 4 KB
//! blocks. This is the only code that calls `littlefs-rust-core`, whose
//! interface is the C one with raw pointers. It exists so that `zeniba-store`
//! can forbid `unsafe`.
//!
//! Nothing here allocates. littlefs takes its caches and state from a
//! [`Memory`] of the caller, and one file or folder is open at a time, inside
//! one call. So no call can run out of memory, and littlefs has no allocator
//! to call. See `rust/crates/zeniba-store/DESIGN.md`.

#![no_std]

use core::cell::UnsafeCell;
use core::ffi::{CStr, c_void};
use core::mem::MaybeUninit;

use littlefs_rust_core::lfs_type::lfs_open_flags::{
    LFS_O_CREAT, LFS_O_RDONLY, LFS_O_TRUNC, LFS_O_WRONLY,
};
use littlefs_rust_core::lfs_type::lfs_type::LFS_TYPE_DIR;
use littlefs_rust_core::{
    Lfs, LfsConfig, LfsDir, LfsFile, LfsFileConfig, LfsInfo, lfs_dir_close, lfs_dir_open,
    lfs_dir_read, lfs_file_close, lfs_file_opencfg, lfs_file_read, lfs_file_seek, lfs_file_write,
    lfs_format, lfs_fs_size, lfs_mkdir, lfs_mount, lfs_remove, lfs_rename, lfs_stat, lfs_unmount,
};

/// The geometry and tuning of V1's private volume: `extmod/vfs_lfsx.c` with a
/// read size of 32, a program size of 256 and a lookahead of 32 bytes.
pub const BLOCK_BYTES: u32 = 4096;
const READ_BYTES: u32 = 32;
const PROGRAM_BYTES: u32 = 256;
const CACHE_BYTES: usize = 1024;
const LOOKAHEAD_BYTES: usize = 32;
const BLOCK_CYCLES: i32 = 100;
/// Longest name of a file or folder.
pub const NAME_BYTES: u32 = 255;
/// V1's limits, which littlefs stores in the superblock.
const FILE_MAX: u32 = i32::MAX as u32;
const ATTRIBUTE_MAX: u32 = 1022;
/// More entries than one folder of an intact volume holds: an entry takes at
/// least 9 bytes, so the 127 pairs of 254 blocks hold fewer than 58,000. A
/// listing that goes on is a loop.
const ENTRIES_MAX: u32 = 1 << 16;

/// The device failed. littlefs stops the operation and reports [`Error::Io`].
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct DeviceError;

/// Blocks of [`BLOCK_BYTES`]. A device checks every range it is given: a
/// damaged volume can ask for any block.
pub trait Device {
    fn read(&mut self, block: u32, offset: u32, out: &mut [u8]) -> Result<(), DeviceError>;
    /// Writes into an erased part of a block.
    fn program(&mut self, block: u32, offset: u32, data: &[u8]) -> Result<(), DeviceError>;
    fn erase(&mut self, block: u32) -> Result<(), DeviceError>;
    fn sync(&mut self) -> Result<(), DeviceError>;
}

/// Why a call failed, the codes of `lfs.h`.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Error {
    /// The device failed.
    Io,
    /// The volume does not read as a littlefs.
    Corrupt,
    NotFound,
    Exists,
    NotADirectory,
    IsADirectory,
    NotEmpty,
    NoSpace,
    NameTooLong,
    /// An argument, or a volume whose geometry is another one.
    Invalid,
    /// No volume is mounted.
    NotMounted,
    Other(i32),
}

impl Error {
    fn of(code: i32) -> Self {
        match code {
            -5 => Self::Io,
            -84 => Self::Corrupt,
            -2 => Self::NotFound,
            -17 => Self::Exists,
            -20 => Self::NotADirectory,
            -21 => Self::IsADirectory,
            -39 => Self::NotEmpty,
            -28 => Self::NoSpace,
            -36 => Self::NameTooLong,
            -22 => Self::Invalid,
            other => Self::Other(other),
        }
    }
}

fn check(code: i32) -> Result<(), Error> {
    if code < 0 {
        Err(Error::of(code))
    } else {
        Ok(())
    }
}

/// What [`Volume::stat`] and [`Volume::list`] tell of one entry.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Entry {
    pub directory: bool,
    /// Bytes of a file, 0 for a folder.
    pub size: u32,
}

#[repr(C, align(4))]
struct Aligned<const N: usize>([u8; N]);

/// The caches and state of one mounted volume, about 3.3 KB. It lies in a static
/// and is lent to a [`Volume`].
pub struct Memory {
    // Cells, because littlefs keeps pointers to them between two calls.
    lfs: UnsafeCell<MaybeUninit<Lfs>>,
    config: UnsafeCell<LfsConfig>,
    read: UnsafeCell<Aligned<CACHE_BYTES>>,
    program: UnsafeCell<Aligned<CACHE_BYTES>>,
    lookahead: UnsafeCell<Aligned<LOOKAHEAD_BYTES>>,
    file: UnsafeCell<Aligned<CACHE_BYTES>>,
}

// SAFETY: the raw pointers in the cells point into the same `Memory` or are set
// anew for each call, and a `Volume` has it to itself.
unsafe impl Send for Memory {}

impl Memory {
    pub const fn new() -> Self {
        Self {
            lfs: UnsafeCell::new(MaybeUninit::zeroed()),
            config: UnsafeCell::new(LfsConfig {
                context: core::ptr::null_mut(),
                read: None,
                prog: None,
                erase: None,
                sync: None,
                read_size: READ_BYTES,
                prog_size: PROGRAM_BYTES,
                block_size: BLOCK_BYTES,
                block_count: 0,
                block_cycles: BLOCK_CYCLES,
                cache_size: CACHE_BYTES as u32,
                lookahead_size: LOOKAHEAD_BYTES as u32,
                compact_thresh: 0,
                read_buffer: core::ptr::null_mut(),
                prog_buffer: core::ptr::null_mut(),
                lookahead_buffer: core::ptr::null_mut(),
                name_max: NAME_BYTES,
                file_max: FILE_MAX,
                attr_max: ATTRIBUTE_MAX,
                metadata_max: 0,
                inline_max: 0,
            }),
            read: UnsafeCell::new(Aligned([0; CACHE_BYTES])),
            program: UnsafeCell::new(Aligned([0; CACHE_BYTES])),
            lookahead: UnsafeCell::new(Aligned([0; LOOKAHEAD_BYTES])),
            file: UnsafeCell::new(Aligned([0; CACHE_BYTES])),
        }
    }
}

impl Default for Memory {
    fn default() -> Self {
        Self::new()
    }
}

/// One littlefs volume on a device. No call writes unless it says so.
pub struct Volume<'m, D: Device> {
    memory: &'m mut Memory,
    device: D,
    mounted: bool,
}

impl<'m, D: Device> Volume<'m, D> {
    /// A volume of `blocks` blocks, not mounted. It touches nothing.
    pub fn new(memory: &'m mut Memory, device: D, blocks: u32) -> Self {
        let read_buffer = memory.read.get().cast::<c_void>();
        let prog_buffer = memory.program.get().cast::<c_void>();
        let lookahead_buffer = memory.lookahead.get().cast::<c_void>();
        let config = memory.config.get_mut();
        config.read = Some(read::<D>);
        config.prog = Some(program::<D>);
        config.erase = Some(erase::<D>);
        config.sync = Some(sync::<D>);
        config.block_count = blocks;
        config.read_buffer = read_buffer;
        config.prog_buffer = prog_buffer;
        config.lookahead_buffer = lookahead_buffer;
        Self {
            memory,
            device,
            mounted: false,
        }
    }

    pub fn device(&mut self) -> &mut D {
        &mut self.device
    }

    pub fn mounted(&self) -> bool {
        self.mounted
    }

    /// The state and configuration for one call into littlefs, which reaches
    /// the device through them until the call returns.
    fn enter(&mut self) -> (*mut Lfs, *const LfsConfig) {
        let config = self.memory.config.get();
        // SAFETY: nothing else reads the cell now. The volume can have moved
        // since the last call, so the device's address is set each time.
        unsafe { (*config).context = core::ptr::from_mut(&mut self.device).cast() };
        (self.memory.lfs.get().cast(), config)
    }

    fn enter_mounted(&mut self) -> Result<*mut Lfs, Error> {
        if self.mounted {
            Ok(self.enter().0)
        } else {
            Err(Error::NotMounted)
        }
    }

    /// Writes a new, empty filesystem. Not while mounted.
    pub fn format(&mut self) -> Result<(), Error> {
        if self.mounted {
            return Err(Error::Invalid);
        }
        let (lfs, config) = self.enter();
        check(lfs_format(lfs, config))
    }

    /// Mounts the volume. Writes nothing.
    pub fn mount(&mut self) -> Result<(), Error> {
        if self.mounted {
            return Ok(());
        }
        let (lfs, config) = self.enter();
        check(lfs_mount(lfs, config))?;
        self.mounted = true;
        Ok(())
    }

    pub fn unmount(&mut self) -> Result<(), Error> {
        let lfs = self.enter_mounted()?;
        self.mounted = false;
        check(lfs_unmount(lfs))
    }

    pub fn stat(&mut self, path: &CStr) -> Result<Entry, Error> {
        let lfs = self.enter_mounted()?;
        let mut info = MaybeUninit::<LfsInfo>::zeroed();
        check(lfs_stat(lfs, path.as_ptr().cast(), info.as_mut_ptr()))?;
        // SAFETY: zeroed is a valid `LfsInfo`, and littlefs has filled it.
        let info = unsafe { info.assume_init_ref() };
        Ok(entry(info))
    }

    /// Runs `body` on the open file and closes it, whatever `body` says. The
    /// first failure counts.
    fn with_file<R>(
        &mut self,
        path: &CStr,
        flags: i32,
        body: impl FnOnce(*mut Lfs, *mut LfsFile) -> Result<R, Error>,
    ) -> Result<R, Error> {
        let buffer = self.memory.file.get().cast::<c_void>();
        let lfs = self.enter_mounted()?;
        let config = LfsFileConfig {
            buffer,
            attrs: core::ptr::null_mut(),
            attr_count: 0,
        };
        let mut file = MaybeUninit::<LfsFile>::zeroed();
        let file = file.as_mut_ptr();
        // `file` and `config` stay until the close below, which takes the file
        // off littlefs's list even if it fails.
        check(lfs_file_opencfg(
            lfs,
            file,
            path.as_ptr().cast(),
            flags,
            &config,
        ))?;
        let result = body(lfs, file);
        let closed = check(lfs_file_close(lfs, file));
        let result = result?;
        closed?;
        Ok(result)
    }

    /// Reads from `offset` into `out` and returns the bytes read, fewer at the
    /// end of the file.
    pub fn read(&mut self, path: &CStr, offset: u32, out: &mut [u8]) -> Result<usize, Error> {
        let offset = i32::try_from(offset).map_err(|_| Error::Invalid)?;
        self.with_file(path, LFS_O_RDONLY, |lfs, file| {
            check(lfs_file_seek(lfs, file, offset, 0))?;
            let mut done = 0;
            while let Some(rest) = out.get_mut(done..)
                && !rest.is_empty()
            {
                let want = u32::try_from(rest.len()).unwrap_or(u32::MAX);
                let got = lfs_file_read(lfs, file, rest.as_mut_ptr().cast(), want);
                check(got)?;
                if got == 0 {
                    break;
                }
                done += got as usize;
            }
            Ok(done)
        })
    }

    /// Replaces the whole file, or makes it. The old content stays until the
    /// close commits the new one in one step. A file that did not exist can be
    /// left empty by a power cut.
    pub fn write(&mut self, path: &CStr, data: &[u8]) -> Result<(), Error> {
        let flags = LFS_O_WRONLY | LFS_O_CREAT | LFS_O_TRUNC;
        self.with_file(path, flags, |lfs, file| {
            let mut rest = data;
            while !rest.is_empty() {
                let want = u32::try_from(rest.len()).unwrap_or(u32::MAX);
                let wrote = lfs_file_write(lfs, file, rest.as_ptr().cast(), want);
                check(wrote)?;
                // A write of nothing would never end.
                let next = rest.get(wrote as usize..).filter(|_| wrote > 0);
                rest = next.ok_or(Error::Io)?;
            }
            Ok(())
        })
    }

    pub fn make_directory(&mut self, path: &CStr) -> Result<(), Error> {
        let lfs = self.enter_mounted()?;
        check(lfs_mkdir(lfs, path.as_ptr().cast()))
    }

    /// Removes a file or an empty folder.
    pub fn remove(&mut self, path: &CStr) -> Result<(), Error> {
        let lfs = self.enter_mounted()?;
        check(lfs_remove(lfs, path.as_ptr().cast()))
    }

    /// Renames in one step: a power cut leaves the old names or the new one.
    pub fn rename(&mut self, from: &CStr, to: &CStr) -> Result<(), Error> {
        let lfs = self.enter_mounted()?;
        check(lfs_rename(lfs, from.as_ptr().cast(), to.as_ptr().cast()))
    }

    /// Calls `visit` for each entry of a folder, without `.` and `..`, until
    /// it returns `false`.
    pub fn list(
        &mut self,
        path: &CStr,
        mut visit: impl FnMut(&[u8], Entry) -> bool,
    ) -> Result<(), Error> {
        let lfs = self.enter_mounted()?;
        let mut directory = MaybeUninit::<LfsDir>::zeroed();
        let directory = directory.as_mut_ptr();
        check(lfs_dir_open(lfs, directory, path.as_ptr().cast()))?;
        let mut info = MaybeUninit::<LfsInfo>::zeroed();
        let mut result = Err(Error::Corrupt);
        for _ in 0..ENTRIES_MAX {
            match lfs_dir_read(lfs, directory, info.as_mut_ptr()) {
                0 => {
                    result = Ok(());
                    break;
                }
                code if code < 0 => {
                    result = Err(Error::of(code));
                    break;
                }
                _ => {}
            }
            // SAFETY: zeroed is a valid `LfsInfo`, and littlefs has filled it.
            let info = unsafe { info.assume_init_ref() };
            let name = info
                .name
                .split(|&byte| byte == 0)
                .next()
                .unwrap_or_default();
            if name != b"." && name != b".." && !visit(name, entry(info)) {
                result = Ok(());
                break;
            }
        }
        let closed = check(lfs_dir_close(lfs, directory));
        result.and(closed)
    }

    /// Blocks in use. littlefs walks every folder and file for this.
    pub fn used_blocks(&mut self) -> Result<u32, Error> {
        let lfs = self.enter_mounted()?;
        let used = lfs_fs_size(lfs);
        u32::try_from(used).map_err(|_| Error::of(used))
    }
}

fn entry(info: &LfsInfo) -> Entry {
    let directory = u32::from(info.type_) == LFS_TYPE_DIR;
    Entry {
        directory,
        size: if directory { 0 } else { info.size },
    }
}

/// The device of a callback.
///
/// # Safety
///
/// `config` is the one of a `Volume<D>` in a call, set by [`Volume::enter`].
unsafe fn device<'a, D>(config: *const LfsConfig) -> &'a mut D {
    // SAFETY: the caller's. The context is the volume's device, which nothing
    // else touches while littlefs runs.
    unsafe { &mut *(*config).context.cast::<D>() }
}

fn status(result: Result<(), DeviceError>) -> i32 {
    match result {
        Ok(()) => 0,
        Err(DeviceError) => littlefs_rust_core::LFS_ERR_IO,
    }
}

unsafe extern "C" fn read<D: Device>(
    config: *const LfsConfig,
    block: u32,
    offset: u32,
    buffer: *mut u8,
    size: u32,
) -> i32 {
    if buffer.is_null() {
        return littlefs_rust_core::LFS_ERR_IO;
    }
    // SAFETY: littlefs passes its own config and `size` bytes that it may
    // write.
    let (device, out) = unsafe {
        (
            device::<D>(config),
            core::slice::from_raw_parts_mut(buffer, size as usize),
        )
    };
    status(device.read(block, offset, out))
}

unsafe extern "C" fn program<D: Device>(
    config: *const LfsConfig,
    block: u32,
    offset: u32,
    buffer: *const u8,
    size: u32,
) -> i32 {
    if buffer.is_null() {
        return littlefs_rust_core::LFS_ERR_IO;
    }
    // SAFETY: as in `read`, for `size` bytes that it may read.
    let (device, data) = unsafe {
        (
            device::<D>(config),
            core::slice::from_raw_parts(buffer, size as usize),
        )
    };
    status(device.program(block, offset, data))
}

unsafe extern "C" fn erase<D: Device>(config: *const LfsConfig, block: u32) -> i32 {
    // SAFETY: as in `read`.
    status(unsafe { device::<D>(config) }.erase(block))
}

unsafe extern "C" fn sync<D: Device>(config: *const LfsConfig) -> i32 {
    // SAFETY: as in `read`.
    status(unsafe { device::<D>(config) }.sync())
}
