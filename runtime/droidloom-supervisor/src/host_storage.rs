//! Android writable state lives directly on the host filesystem.

use std::fs;
use std::io;
use std::os::unix::fs::{MetadataExt, PermissionsExt, lchown};
use std::path::Path;

/// Names below `CellSpec::data_dir`, bind mounted at the matching Android paths.
pub const DIRECTORIES: [&str; 2] = ["data", "metadata"];
/// The file below `CellSpec::data_dir` with the password that unlocks Android's
/// user. Root alone reads it, and it is no part of Android's storage.
pub const CREDENTIAL: &str = "credential";

fn invalid(message: impl Into<String>) -> io::Error {
    io::Error::new(io::ErrorKind::InvalidInput, message.into())
}

pub(crate) fn check_parent(parent: &Path) -> io::Result<()> {
    // Ancestors must prevent the desktop user from replacing any mount source.
    for path in parent.ancestors() {
        let m = fs::symlink_metadata(path)?;
        if !m.is_dir() || m.uid() != 0 || m.mode() & 0o022 != 0 {
            return Err(invalid(format!(
                "unsafe Android storage parent: {}",
                path.display()
            )));
        }
    }
    Ok(())
}

fn reject_legacy(parent: &Path) -> io::Result<()> {
    for name in ["data.img", "metadata.img"] {
        match fs::symlink_metadata(parent.join(name)) {
            Ok(_) => {
                return Err(invalid(format!(
                    "{} contains legacy Android images; stop Droidloom and use migrate-storage into a new directory before activation",
                    parent.display()
                )));
            }
            Err(e) if e.kind() == io::ErrorKind::NotFound => (),
            Err(e) => return Err(e),
        }
    }
    Ok(())
}

/// Validate direct directories without following links or accepting old images.
/// Android owns the inner directory modes/IDs; the outer parent stays private.
pub fn validate(parent: &Path) -> io::Result<()> {
    check_parent(parent)?;
    reject_legacy(parent)?;
    for name in DIRECTORIES {
        let path = parent.join(name);
        if !fs::symlink_metadata(&path)?.is_dir() {
            return Err(invalid(format!(
                "{} is not a direct directory",
                path.display()
            )));
        }
    }
    Ok(())
}

/// Provision a new directory layout; never replace images or reset existing data.
///
/// Each new directory starts like the root of a freshly formatted image
/// (0755, root): Android's system services must traverse `/metadata` before
/// init adjusts anything below it, or aconfigd cannot create the flag storage
/// and system_server aborts. The private parent keeps host users out.
pub fn prepare(parent: &Path) -> io::Result<()> {
    check_parent(parent)?;
    reject_legacy(parent)?;
    for name in DIRECTORIES {
        let path = parent.join(name);
        match fs::symlink_metadata(&path) {
            Ok(m) if m.is_dir() => (),
            Ok(_) => {
                return Err(invalid(format!(
                    "unsafe Android storage: {}",
                    path.display()
                )));
            }
            Err(e) if e.kind() == io::ErrorKind::NotFound => {
                fs::create_dir(&path)?;
                fs::set_permissions(&path, fs::Permissions::from_mode(0o755))?;
            }
            Err(e) => return Err(e),
        }
    }
    fs::File::open(parent)?.sync_all()
}

/// Let Android's system services into `metadata` when it was made private,
/// as storage made before [`prepare`] created it 0755, or by other packaging,
/// still is. Android init never adjusts that root (it does set `/data` to
/// 0771), so aconfigd could not create the flag storage and `system_server`
/// aborted on its missing flags. The private parent keeps host users out.
///
/// # Errors
///
/// Fails when `metadata` cannot be read or its mode changed.
pub fn open_metadata(parent: &Path) -> io::Result<()> {
    let path = parent.join("metadata");
    if fs::symlink_metadata(&path)?.mode() & 0o001 == 0 {
        fs::set_permissions(&path, fs::Permissions::from_mode(0o755))?;
    }
    Ok(())
}

const ANDROID_FIRST_APP_UID: u32 = 10_000;

fn is_mapped_app_uid(uid: u32, subuid_start: u32, subuid_count: u32) -> bool {
    let Some(min_uid) = subuid_start.checked_add(ANDROID_FIRST_APP_UID) else {
        return false;
    };
    let Some(max_uid) = subuid_start.checked_add(subuid_count) else {
        return false;
    };
    uid >= min_uid && uid < max_uid
}

fn lchown_stale_app_tree(
    path: &Path,
    target_uid: u32,
    subuid_start: u32,
    subuid_count: u32,
) -> io::Result<usize> {
    let meta = fs::symlink_metadata(path)?;
    let mut fixed = 0usize;
    if meta.uid() != target_uid && is_mapped_app_uid(meta.uid(), subuid_start, subuid_count) {
        lchown(path, Some(target_uid), None)?;
        fixed += 1;
    }
    if meta.is_dir() {
        for entry in fs::read_dir(path)? {
            let entry = entry?;
            fixed += lchown_stale_app_tree(&entry.path(), target_uid, subuid_start, subuid_count)?;
        }
    }
    Ok(fixed)
}

/// Reconcile stale app UIDs inside `/data/media/0/Android/{data,obb}/<pkg>`.
///
/// Earlier releases could leave `<pkg>/{files,cache}` owned by an old app UID
/// when an app was uninstalled and later reinstalled with a new `u0_a*` UID.
/// Because external app directories are mode `0770` with group `ext_data_rw`,
/// the reinstalled app then fails with `EACCES` on its own cache/files tree.
///
/// Only entries whose current owner is another mapped Android app UID
/// (`>= subuid_start + 10000`) are reassigned via `lchown` (never following
/// symlinks), leaving system/root/media_rw ownership untouched.
pub fn reconcile_external_app_data_owners(
    parent: &Path,
    subuid_start: u32,
    subuid_count: u32,
) -> io::Result<usize> {
    let mut total_fixed = 0usize;
    for rel in ["data/media/0/Android/data", "data/media/0/Android/obb"] {
        let base = parent.join(rel);
        let entries = match fs::read_dir(&base) {
            Ok(entries) => entries,
            Err(e) if e.kind() == io::ErrorKind::NotFound => continue,
            Err(e) => return Err(e),
        };
        for pkg_entry in entries {
            let pkg_entry = pkg_entry?;
            let pkg_path = pkg_entry.path();
            let Ok(pkg_meta) = fs::symlink_metadata(&pkg_path) else {
                continue;
            };
            if !pkg_meta.is_dir() {
                continue;
            }
            let target_uid = pkg_meta.uid();
            if !is_mapped_app_uid(target_uid, subuid_start, subuid_count) {
                continue;
            }
            let Ok(children) = fs::read_dir(&pkg_path) else {
                continue;
            };
            let mut pkg_fixed = 0usize;
            for child in children.flatten() {
                let child_path = child.path();
                let Ok(child_meta) = fs::symlink_metadata(&child_path) else {
                    continue;
                };
                if child_meta.uid() != target_uid
                    && is_mapped_app_uid(child_meta.uid(), subuid_start, subuid_count)
                {
                    pkg_fixed += lchown_stale_app_tree(
                        &child_path,
                        target_uid,
                        subuid_start,
                        subuid_count,
                    )?;
                }
            }
            if pkg_fixed > 0 {
                eprintln!(
                    "droidloom-supervisor: reconciled {pkg_fixed} stale external storage entries for {} (uid {target_uid})",
                    pkg_path.display()
                );
                total_fixed += pkg_fixed;
            }
        }
    }
    Ok(total_fixed)
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn legacy_storage_is_never_silently_reset() {
        let root = tempfile::tempdir().unwrap();
        fs::write(root.path().join("data.img"), b"existing user data").unwrap();
        assert!(reject_legacy(root.path()).is_err());
        assert!(!root.path().join("data").exists());
        assert_eq!(
            fs::read(root.path().join("data.img")).unwrap(),
            b"existing user data"
        );
    }

    #[test]
    fn private_metadata_opens_to_android_services() {
        let root = tempfile::tempdir().unwrap();
        let metadata = root.path().join("metadata");
        fs::create_dir(&metadata).unwrap();
        let mode = |path: &Path| fs::metadata(path).unwrap().mode() & 0o777;

        fs::set_permissions(&metadata, fs::Permissions::from_mode(0o700)).unwrap();
        open_metadata(root.path()).unwrap();
        assert_eq!(mode(&metadata), 0o755);

        fs::set_permissions(&metadata, fs::Permissions::from_mode(0o711)).unwrap();
        open_metadata(root.path()).unwrap();
        assert_eq!(mode(&metadata), 0o711);
    }

    #[test]
    fn mapped_app_uid_range_and_empty_reconcile_are_safe() {
        assert!(!is_mapped_app_uid(0, 100_000, 100_000));
        assert!(!is_mapped_app_uid(100_000, 100_000, 100_000));
        assert!(!is_mapped_app_uid(101_023, 100_000, 100_000));
        assert!(is_mapped_app_uid(110_000, 100_000, 100_000));
        assert!(is_mapped_app_uid(110_112, 100_000, 100_000));
        assert!(!is_mapped_app_uid(200_000, 100_000, 100_000));

        let root = tempfile::tempdir().unwrap();
        assert_eq!(
            reconcile_external_app_data_owners(root.path(), 100_000, 100_000).unwrap(),
            0
        );
        let app_dir = root.path().join("data/media/0/Android/data/com.example.app/files");
        fs::create_dir_all(&app_dir).unwrap();
        assert_eq!(
            reconcile_external_app_data_owners(root.path(), 100_000, 100_000).unwrap(),
            0
        );
    }
}
