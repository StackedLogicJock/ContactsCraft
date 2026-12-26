//! Canonicalized automation read/write root sandboxing (ArtCraft Rule 18).

use std::ffi::OsString;
use std::fs;
use std::path::{Component, Path, PathBuf};

use crate::commands::EngineError;

/// Canonicalized root directories enforced for automation and MCP file access (ArtCraft Rule 18).
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct AutomationRoots {
    read_root: PathBuf,
    write_root: PathBuf,
}

impl AutomationRoots {
    /// Validate and canonicalize both required automation root directories.
    pub fn new(read_root: &Path, write_root: &Path) -> Result<Self, EngineError> {
        let canon_read = canonicalize_dir(read_root, "read")?;
        let canon_write = canonicalize_dir(write_root, "write")?;
        Ok(Self {
            read_root: canon_read,
            write_root: canon_write,
        })
    }

    /// Canonicalized read root directory.
    #[must_use]
    pub fn read_root(&self) -> &Path {
        &self.read_root
    }

    /// Canonicalized write root directory.
    #[must_use]
    pub fn write_root(&self) -> &Path {
        &self.write_root
    }

    /// Verify that `path` resolves inside `read_root`.
    pub fn check_read_path(&self, path: &Path) -> Result<PathBuf, EngineError> {
        let candidate = resolve_candidate(path, &self.read_root)?;
        let canon = candidate
            .canonicalize()
            .map_err(|source| EngineError::InvalidPath {
                path: path.to_path_buf(),
                reason: source.to_string(),
            })?;
        if !canon.starts_with(&self.read_root) {
            return Err(EngineError::PathOutsideRoot {
                access: "read",
                path: path.to_path_buf(),
                root: self.read_root.clone(),
            });
        }
        Ok(canon)
    }

    /// Verify that `path` (or its deepest existing ancestor when creating nested directories or a
    /// new file) resolves inside `write_root` without parent traversal or symlink escapes.
    pub fn check_write_path(&self, path: &Path) -> Result<PathBuf, EngineError> {
        let candidate = resolve_candidate(path, &self.write_root)?;
        if has_parent_dir_component(&candidate) {
            return Err(EngineError::PathOutsideRoot {
                access: "write",
                path: path.to_path_buf(),
                root: self.write_root.clone(),
            });
        }

        // Check target itself without following symlinks so dangling symlinks are rejected.
        if let Ok(meta) = fs::symlink_metadata(&candidate) {
            if meta.file_type().is_symlink() {
                return Err(EngineError::PathOutsideRoot {
                    access: "write",
                    path: path.to_path_buf(),
                    root: self.write_root.clone(),
                });
            }
            let canon = candidate
                .canonicalize()
                .map_err(|source| EngineError::InvalidPath {
                    path: path.to_path_buf(),
                    reason: source.to_string(),
                })?;
            if !canon.starts_with(&self.write_root) {
                return Err(EngineError::PathOutsideRoot {
                    access: "write",
                    path: path.to_path_buf(),
                    root: self.write_root.clone(),
                });
            }
            return Ok(canon);
        }

        // Walk upward to the deepest existing ancestor, collecting clean relative tail names.
        let mut cursor = candidate.as_path();
        let mut tail: Vec<OsString> = Vec::new();
        while fs::symlink_metadata(cursor).is_err() {
            let Some(name) = cursor.file_name() else {
                return Err(EngineError::InvalidPath {
                    path: path.to_path_buf(),
                    reason: "no existing ancestor directory found".to_owned(),
                });
            };
            tail.push(name.to_os_string());
            cursor = cursor.parent().ok_or_else(|| EngineError::InvalidPath {
                path: path.to_path_buf(),
                reason: "path has no parent directory".to_owned(),
            })?;
        }

        if fs::symlink_metadata(cursor).is_ok_and(|m| m.file_type().is_symlink()) {
            return Err(EngineError::PathOutsideRoot {
                access: "write",
                path: path.to_path_buf(),
                root: self.write_root.clone(),
            });
        }

        let canon_ancestor = cursor
            .canonicalize()
            .map_err(|source| EngineError::InvalidPath {
                path: path.to_path_buf(),
                reason: source.to_string(),
            })?;
        if !canon_ancestor.starts_with(&self.write_root) {
            return Err(EngineError::PathOutsideRoot {
                access: "write",
                path: path.to_path_buf(),
                root: self.write_root.clone(),
            });
        }

        let mut resolved = canon_ancestor;
        for part in tail.into_iter().rev() {
            resolved.push(part);
        }
        Ok(resolved)
    }
}

fn canonicalize_dir(dir: &Path, label: &'static str) -> Result<PathBuf, EngineError> {
    if !dir.is_dir() {
        return Err(EngineError::InvalidAutomationRoot {
            label,
            path: dir.to_path_buf(),
        });
    }
    dir.canonicalize()
        .map_err(|_| EngineError::InvalidAutomationRoot {
            label,
            path: dir.to_path_buf(),
        })
}

fn resolve_candidate(path: &Path, root: &Path) -> Result<PathBuf, EngineError> {
    if path.as_os_str().is_empty() {
        return Err(EngineError::InvalidPath {
            path: path.to_path_buf(),
            reason: "path is empty".to_owned(),
        });
    }
    if path.is_absolute() {
        Ok(path.to_path_buf())
    } else {
        Ok(root.join(path))
    }
}

fn has_parent_dir_component(path: &Path) -> bool {
    path.components().any(|c| matches!(c, Component::ParentDir))
}
