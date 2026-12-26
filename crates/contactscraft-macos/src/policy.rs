//! Safe, cross-platform container classification, mirrored-folder skipping, primary write
//! container selection, and `CNErrorDomain` / `NSCocoaErrorDomain` error mapping.

use std::collections::HashSet;

/// Classification matching `CNContainerType`.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum ContainerKind {
    Unassigned,
    Local,
    Exchange,
    CardDav,
}

impl ContainerKind {
    /// Convert Apple's raw `CNContainerType` integer value.
    #[must_use]
    pub const fn from_raw(raw: isize) -> Self {
        match raw {
            1 => Self::Local,
            2 => Self::Exchange,
            3 => Self::CardDav,
            _ => Self::Unassigned,
        }
    }
}

/// Snapshot of a local macOS Contacts container used for pure policy decisions.
#[derive(Debug, Clone, PartialEq, Eq)]
pub struct BridgedContainer {
    pub id: String,
    pub name: String,
    pub kind: ContainerKind,
    pub is_default: bool,
}

/// Return `true` when `container` represents a known read-only system container.
#[must_use]
pub fn is_read_only_container(container: &BridgedContainer) -> bool {
    let low = container.name.trim().to_ascii_lowercase();
    [
        "found in apps",
        "siri",
        "suggestions",
        "birthdays",
        "holidays",
    ]
    .iter()
    .any(|marker| low.contains(marker))
}

/// Return `true` when `container` represents Apple's primary iCloud CardDAV container.
#[must_use]
pub fn is_apple_icloud_container(container: &BridgedContainer) -> bool {
    if container.kind != ContainerKind::CardDav || is_read_only_container(container) {
        return false;
    }
    let low = container.name.trim().to_ascii_lowercase();
    matches!(
        low.as_str(),
        "icloud" | "icloud contacts" | "apple" | "mobileme"
    ) || low.contains("icloud")
        || low.contains("mobileme")
        || ((low == "card" || low.is_empty()) && container.is_default)
}

/// Infer which cloud provider (if any) a macOS Contacts container mirrors.
#[must_use]
pub fn infer_provider_hint(container: &BridgedContainer) -> Option<&'static str> {
    let low = container.name.trim().to_ascii_lowercase();
    if low.contains("google") || low.contains("gmail") {
        return Some("google");
    }
    if container.kind == ContainerKind::Exchange
        || low.contains("exchange")
        || low.contains("outlook")
        || low.contains("microsoft")
        || low.contains("office 365")
        || low.contains("m365")
    {
        return Some("m365");
    }
    if is_apple_icloud_container(container) {
        return Some("icloud");
    }
    None
}

/// Return a concise human-readable label for a container using official `macOS` casing.
#[must_use]
pub fn container_display_label(container: &BridgedContainer) -> String {
    match infer_provider_hint(container) {
        Some("icloud") => "iCloud".to_owned(),
        Some("google") => "Google (macOS)".to_owned(),
        Some("m365") => "Exchange (macOS)".to_owned(),
        _ if container.kind == ContainerKind::Local => "On My Mac".to_owned(),
        _ => {
            let trimmed = container.name.trim();
            if trimmed.is_empty() {
                "macOS (Local)".to_owned()
            } else {
                trimmed.to_owned()
            }
        }
    }
}

/// Return `true` when a mirrored container must be skipped because its direct cloud connector
/// is enabled.
#[must_use]
pub fn should_skip_mirrored_container(
    container: &BridgedContainer,
    enabled_cloud_providers: &HashSet<String>,
) -> bool {
    let Some(hint) = infer_provider_hint(container) else {
        return false;
    };
    enabled_cloud_providers.contains(hint)
}

/// Select the sole verified writable primary container for newly created contacts.
///
/// Targets only a verified primary iCloud container (when direct iCloud sync is disabled) or
/// a verified `On My Mac` (`ContainerKind::Local`) container. Never selects mirrored
/// Google/Exchange containers or arbitrary third-party CardDAV containers.
#[must_use]
pub fn select_primary_write_container(
    containers: &[BridgedContainer],
    enabled_cloud_providers: &HashSet<String>,
) -> Option<BridgedContainer> {
    if !enabled_cloud_providers.contains("icloud") {
        let icloud_candidates: Vec<&BridgedContainer> = containers
            .iter()
            .filter(|c| is_apple_icloud_container(c) && !is_read_only_container(c))
            .collect();
        if let Some(primary) = icloud_candidates
            .iter()
            .copied()
            .find(|c| c.is_default)
            .or_else(|| icloud_candidates.first().copied())
        {
            return Some(primary.clone());
        }
    }

    let local_candidates: Vec<&BridgedContainer> = containers
        .iter()
        .filter(|c| c.kind == ContainerKind::Local && !is_read_only_container(c))
        .collect();
    local_candidates
        .iter()
        .copied()
        .find(|c| c.is_default)
        .or_else(|| local_candidates.first().copied())
        .cloned()
}

/// Classified `Contacts.framework` save error categories.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum MacOsSaveErrorKind {
    /// `CNErrorDomain Code=206` (policy/read-only record rejected).
    SkippedReadOnly,
    /// `CNErrorDomain Code=205` (read-only container).
    ReadOnlyContainer,
    /// `NSCocoaErrorDomain Code=134092` (mirrored or faulting CoreData container).
    MirroredOrFaultingContainer,
    /// `CNErrorDomain Code=200` (record does not exist).
    RecordNotFound,
    /// Any other framework error.
    Other,
}

/// Classify an `NSError` domain and code returned by `CNContactStore`.
#[must_use]
pub fn classify_macos_save_error(domain: &str, code: i64) -> MacOsSaveErrorKind {
    match (domain, code) {
        ("CNErrorDomain", 206) => MacOsSaveErrorKind::SkippedReadOnly,
        ("CNErrorDomain", 205) => MacOsSaveErrorKind::ReadOnlyContainer,
        ("NSCocoaErrorDomain", 134092) => MacOsSaveErrorKind::MirroredOrFaultingContainer,
        ("CNErrorDomain", 200) => MacOsSaveErrorKind::RecordNotFound,
        _ => MacOsSaveErrorKind::Other,
    }
}

/// Classify a `Contacts.framework` save error using domain/code first, falling back to
/// nested/formatted error text (e.g. wrapped `NSUnderlyingError` descriptions).
#[must_use]
pub fn classify_macos_save_error_with_text(
    domain: &str,
    code: i64,
    text: &str,
) -> MacOsSaveErrorKind {
    let direct = classify_macos_save_error(domain, code);
    if direct != MacOsSaveErrorKind::Other {
        return direct;
    }
    let low = text.to_ascii_lowercase();
    if low.contains("code=134092")
        || (low.contains("134092")
            && (low.contains("nscocoaerrordomain") || low.contains("underlying")))
    {
        return MacOsSaveErrorKind::MirroredOrFaultingContainer;
    }
    if low.contains("code=206") || low.contains("skipped_read_only") {
        return MacOsSaveErrorKind::SkippedReadOnly;
    }
    if low.contains("code=205") || low.contains("read_only_container") {
        return MacOsSaveErrorKind::ReadOnlyContainer;
    }
    if low.contains("code=200") && low.contains("cnerrordomain") {
        return MacOsSaveErrorKind::RecordNotFound;
    }
    MacOsSaveErrorKind::Other
}

/// Return the canonical `read_only_reason` string stored on skipped links.
#[must_use]
pub const fn skip_reason_label(kind: MacOsSaveErrorKind) -> Option<&'static str> {
    match kind {
        MacOsSaveErrorKind::SkippedReadOnly => Some("skipped_read_only"),
        MacOsSaveErrorKind::ReadOnlyContainer => Some("read_only_container"),
        MacOsSaveErrorKind::MirroredOrFaultingContainer => Some("mirrored_or_faulting_container"),
        MacOsSaveErrorKind::RecordNotFound | MacOsSaveErrorKind::Other => None,
    }
}
