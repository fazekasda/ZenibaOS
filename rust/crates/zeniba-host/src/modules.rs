//! Where the module of `-m` lies. The same search will serve `import` once the
//! VM has it (RS32).

use std::path::{Path, PathBuf};

#[derive(Debug, PartialEq, Eq)]
pub enum Found {
    /// A `.py` or `.mpy` file.
    File(PathBuf),
    /// A package, or a module in one. Running it needs `import`.
    Package,
    Missing,
}

/// The folders that are searched: the current one, then those of
/// `MICROPYPATH`. `.frozen` names no folder here.
pub fn search_path(variable: &str, home: Option<&Path>) -> Vec<PathBuf> {
    let mut path = vec![PathBuf::from(".")];
    for entry in variable.split(':') {
        match (entry.strip_prefix("~/"), home) {
            _ if entry.is_empty() || entry == ".frozen" => {}
            (Some(rest), Some(home)) => path.push(home.join(rest)),
            _ => path.push(PathBuf::from(entry)),
        }
    }
    path
}

/// Looks for a dotted name as MicroPython does: in each folder a package, then
/// a `.py` file, then an `.mpy` file.
pub fn find(name: &str, path: &[PathBuf]) -> Found {
    if name
        .split('.')
        .any(|part| part.is_empty() || part.contains('/'))
    {
        return Found::Missing;
    }
    let relative: PathBuf = name.split('.').collect();
    for folder in path {
        let plain = folder.join(&relative);
        let found = if plain.is_dir() {
            Some(Found::Package)
        } else {
            ["py", "mpy"]
                .iter()
                .map(|extension| plain.with_extension(extension))
                .find(|file| file.is_file())
                .map(Found::File)
        };
        if let Some(found) = found {
            // A parent with an `__init__` would have to run first.
            let in_package = relative.ancestors().skip(1).any(|parent| {
                !parent.as_os_str().is_empty()
                    && ["__init__.py", "__init__.mpy"]
                        .iter()
                        .any(|init| folder.join(parent).join(init).is_file())
            });
            return if in_package { Found::Package } else { found };
        }
    }
    Found::Missing
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn path_entries() {
        let path = search_path(".frozen:/a::~/b", Some(Path::new("/h")));
        assert_eq!(path, [".", "/a", "/h/b"].map(PathBuf::from));
    }

    #[test]
    fn bad_names_are_missing() {
        for name in ["", "a.", ".a", "a/b"] {
            assert_eq!(find(name, &[PathBuf::from(".")]), Found::Missing);
        }
    }
}
