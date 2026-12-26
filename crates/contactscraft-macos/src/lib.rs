//! Isolated V2 native macOS `Contacts.framework` adapter and cross-platform container policy.

pub mod bridge;
pub mod policy;

pub use bridge::MacOsContactsConnector;
pub use policy::{
    BridgedContainer, ContainerKind, MacOsSaveErrorKind, classify_macos_save_error,
    classify_macos_save_error_with_text, container_display_label, infer_provider_hint,
    is_apple_icloud_container, is_read_only_container, select_primary_write_container,
    should_skip_mirrored_container, skip_reason_label,
};
