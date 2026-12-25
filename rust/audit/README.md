# Audits

`rust/check full` runs the four audits of this folder.

| Script | Fails on |
| --- | --- |
| `objects` | An object in the image that `rustc` did not build and that `objects.allow` does not name. A native library that a build script links |
| `licences` | A crate under a licence or from a source that `deny.toml` does not allow |
| `origins` | A listed file that is missing or whose licence `deny.toml` does not allow or is written with parentheses. An unlisted file with an origin marker or a copyright notice. An unlisted binary file |
| `ramcode` | SRAM code that runs while the flash cannot be read, and branches to, calls or loads an address in flash or PSRAM. A root that is missing, or an allowance that nothing uses |

## SRAM code

While the flash service erases or programs a sector, neither flash nor PSRAM can be read. `ramcode` disassembles the linked image and follows every branch and call from the masked section, `write_flash_timing`, the handler of the vector table and core 1's handler of the inter-core FIFO. An address in flash or PSRAM is allowed only where `ramcode.allow` names it with its reason. Calls through a register are followed where the address is built in the same function, and need an allowance otherwise. Constants are tracked straight through a function and not along its branches, and data in SRAM that holds an address of flash is not seen.

## Copied files

A file with substantial copied code is listed in `origins.tsv` and keeps its copyright notice. It also carries a marker: a comment line that starts with the word `Origin:` followed by the source. For example `// Origin: https://example.org/file.rs at 1234abc, MIT.`

The audit finds markers and copyright notices. It cannot find a copy that has neither, so the reviewer looks for that.

## Planted cases

`planted` puts one bad case before each audit and expects it to fail. It is not part of `check` or CI. It waits until the maintainer opens a test stage.
