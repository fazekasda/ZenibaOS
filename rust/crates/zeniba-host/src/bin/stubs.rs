//! Writes the `.pyi` stubs of the modules of `zeniba-pyapi` into a folder.
//!
//! ```sh
//! stubs FOLDER
//! ```

use std::path::PathBuf;
use std::process::ExitCode;

fn main() -> ExitCode {
    let Some(folder) = std::env::args_os().nth(1).map(PathBuf::from) else {
        eprintln!("usage: stubs FOLDER");
        return ExitCode::FAILURE;
    };
    for (name, text) in zeniba_pyapi::STUBS {
        // A submodule lies in the folder of its package.
        let mut file = folder.clone();
        file.extend(name.split('.'));
        let package = zeniba_pyapi::STUBS
            .iter()
            .any(|(other, _)| other.strip_prefix(name).is_some_and(|r| r.starts_with('.')));
        if package {
            file.push("__init__");
        }
        file.set_extension("pyi");
        let written = file
            .parent()
            .map_or(Ok(()), std::fs::create_dir_all)
            .and_then(|()| std::fs::write(&file, text));
        if let Err(error) = written {
            eprintln!("stubs: {}: {error}", file.display());
            return ExitCode::FAILURE;
        }
    }
    ExitCode::SUCCESS
}
