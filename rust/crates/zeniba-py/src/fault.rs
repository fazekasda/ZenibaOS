/// Why a step of the VM did not finish.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Fault {
    /// No free block is large enough. The VM collects and repeats the step.
    NoSpace,
    /// A Python exception. The object is already stored in the VM.
    Raise,
    /// A broken invariant, such as a bad reference. It ends the process.
    Corrupt,
    /// A long `bytearray` that a writer fills is full and has to hold this many
    /// bytes. Only the frames of `vm::display` write so much into one, and
    /// they catch it.
    Grow(u32),
}
