//! Native macOS `Contacts.framework` connector (`ProviderClient` + `SyncConnector`).
//!
//! All `unsafe` Objective-C framework calls are confined strictly to `mod native` inside
//! this file behind `#[cfg(target_os = "macos")]`, with a `// SAFETY:` comment on every block.

use std::collections::HashSet;

use contactscraft_core::{CanonicalContact, ProviderKind, ProviderLink};
use contactscraft_sync::{
    BoxFuture, ProviderClient, ProviderCredentials, PullResult, PushResult, RemoteContactRecord,
    SyncConnector, SyncError,
};

/// Connector targeting the local macOS `Contacts.framework` store.
#[derive(Debug, Clone, Default)]
pub struct MacOsContactsConnector {
    enabled_cloud_providers: HashSet<String>,
}

impl MacOsContactsConnector {
    /// Construct a connector skipping mirrored containers whose direct cloud provider key
    /// appears in `enabled_cloud_providers`.
    #[must_use]
    pub fn new(enabled_cloud_providers: HashSet<String>) -> Self {
        let normalized = enabled_cloud_providers
            .into_iter()
            .map(|s| s.trim().to_ascii_lowercase())
            .collect();
        Self {
            enabled_cloud_providers: normalized,
        }
    }

    /// Return the set of direct cloud provider keys whose mirrored containers are skipped.
    #[must_use]
    pub fn enabled_cloud_providers(&self) -> &HashSet<String> {
        &self.enabled_cloud_providers
    }
}

impl SyncConnector for MacOsContactsConnector {
    fn provider(&self) -> ProviderKind {
        ProviderKind::MacOs
    }

    fn check_health(&self) -> Result<(), SyncError> {
        #[cfg(target_os = "macos")]
        {
            native::check_authorization()
        }
        #[cfg(not(target_os = "macos"))]
        {
            Err(SyncError::Unsupported(
                "Local macOS Contacts is only available on macOS",
            ))
        }
    }
}

impl ProviderClient for MacOsContactsConnector {
    fn provider(&self) -> ProviderKind {
        ProviderKind::MacOs
    }

    fn pull<'a>(
        &'a self,
        _creds: &'a ProviderCredentials,
        _sync_token: Option<&'a str>,
    ) -> BoxFuture<'a, Result<PullResult, SyncError>> {
        let enabled = self.enabled_cloud_providers.clone();
        Box::pin(async move {
            #[cfg(target_os = "macos")]
            {
                tokio::task::spawn_blocking(move || native::pull_blocking(&enabled))
                    .await
                    .map_err(|e| SyncError::Io(format!("macOS Contacts worker failed: {e}")))?
            }
            #[cfg(not(target_os = "macos"))]
            {
                let _ = enabled;
                Err(SyncError::Unsupported(
                    "Local macOS Contacts is only available on macOS",
                ))
            }
        })
    }

    fn push<'a>(
        &'a self,
        _creds: &'a ProviderCredentials,
        contact: &'a CanonicalContact,
        existing_link: Option<&'a ProviderLink>,
        _existing_remote: &'a [RemoteContactRecord],
        _group_names: &'a [String],
    ) -> BoxFuture<'a, Result<PushResult, SyncError>> {
        let enabled = self.enabled_cloud_providers.clone();
        let contact_owned = contact.clone();
        let existing_id = existing_link.map(|l| l.remote_id.clone());
        let existing_avatar_hash = existing_link.and_then(|l| l.last_synced_avatar_hash.clone());
        Box::pin(async move {
            #[cfg(target_os = "macos")]
            {
                tokio::task::spawn_blocking(move || {
                    native::push_blocking(
                        &enabled,
                        &contact_owned,
                        existing_id.as_deref(),
                        existing_avatar_hash.as_deref(),
                    )
                })
                .await
                .map_err(|e| SyncError::Io(format!("macOS Contacts worker failed: {e}")))?
            }
            #[cfg(not(target_os = "macos"))]
            {
                let _ = (enabled, contact_owned, existing_id, existing_avatar_hash);
                Err(SyncError::Unsupported(
                    "Local macOS Contacts is only available on macOS",
                ))
            }
        })
    }

    fn delete_contact<'a>(
        &'a self,
        _creds: &'a ProviderCredentials,
        remote_id: &'a str,
    ) -> BoxFuture<'a, Result<bool, SyncError>> {
        let rid = remote_id.to_owned();
        Box::pin(async move {
            #[cfg(target_os = "macos")]
            {
                tokio::task::spawn_blocking(move || native::delete_blocking(&rid))
                    .await
                    .map_err(|e| SyncError::Io(format!("macOS Contacts worker failed: {e}")))?
            }
            #[cfg(not(target_os = "macos"))]
            {
                let _ = rid;
                Err(SyncError::Unsupported(
                    "Local macOS Contacts is only available on macOS",
                ))
            }
        })
    }
}

#[cfg(target_os = "macos")]
#[allow(unsafe_code)]
mod native {
    use std::cell::RefCell;
    use std::collections::{BTreeMap, HashSet};
    use std::ptr::NonNull;

    use std::sync::mpsc;
    use std::time::Duration;

    use block2::{RcBlock, StackBlock};
    use contactscraft_core::{
        AddressEntry, CanonicalContact, EmailEntry, PhoneEntry, ProviderKind, normalize_email,
        phone_match_keys,
    };
    use contactscraft_sync::{PullResult, PushResult, RemoteContactRecord, SyncError};
    use objc2::AnyThread;
    use objc2::rc::Retained;
    use objc2::runtime::{Bool, ProtocolObject};
    use objc2_contacts::{
        CNAuthorizationStatus, CNContact, CNContactBirthdayKey, CNContactDatesKey,
        CNContactDepartmentNameKey, CNContactEmailAddressesKey, CNContactFamilyNameKey,
        CNContactFetchRequest, CNContactGivenNameKey, CNContactIdentifierKey,
        CNContactImageDataAvailableKey, CNContactImageDataKey, CNContactInstantMessageAddressesKey,
        CNContactJobTitleKey, CNContactMiddleNameKey, CNContactNamePrefixKey,
        CNContactNameSuffixKey, CNContactNicknameKey, CNContactNonGregorianBirthdayKey,
        CNContactNoteKey, CNContactOrganizationNameKey, CNContactPhoneNumbersKey,
        CNContactPhoneticFamilyNameKey, CNContactPhoneticGivenNameKey,
        CNContactPhoneticMiddleNameKey, CNContactPhoneticOrganizationNameKey,
        CNContactPostalAddressesKey, CNContactPreviousFamilyNameKey, CNContactRelationsKey,
        CNContactSocialProfilesKey, CNContactStore, CNContactThumbnailImageDataKey,
        CNContactTypeKey, CNContactUrlAddressesKey, CNContainer, CNEntityType, CNGroup,
        CNKeyDescriptor, CNLabelHome, CNLabelOther, CNLabelPhoneNumberMain,
        CNLabelPhoneNumberMobile, CNLabelWork, CNLabeledValue, CNMutableContact,
        CNMutablePostalAddress, CNPhoneNumber, CNPostalAddress, CNSaveRequest,
    };
    use objc2_foundation::{
        NSArray, NSCalendar, NSCalendarIdentifierGregorian, NSCopying, NSData, NSDateComponents,
        NSError, NSMutableCopying, NSPredicate, NSString, NSUnderlyingErrorKey,
    };
    use sha2::{Digest, Sha256};

    use crate::policy::{
        BridgedContainer, ContainerKind, MacOsSaveErrorKind, classify_macos_save_error_with_text,
        container_display_label, is_read_only_container, select_primary_write_container,
        should_skip_mirrored_container, skip_reason_label,
    };

    fn catch_objc<T, F>(op: &str, f: F) -> Result<T, SyncError>
    where
        F: FnOnce() -> Result<T, SyncError>,
    {
        match objc2::exception::catch(std::panic::AssertUnwindSafe(f)) {
            Ok(res) => res,
            Err(Some(exc)) => Err(SyncError::Io(format!(
                "macOS Contacts exception during {op}: {exc}"
            ))),
            Err(None) => Err(SyncError::Io(format!(
                "macOS Contacts threw an unknown Objective-C exception during {op}"
            ))),
        }
    }

    fn request_contacts_access() -> Result<(), SyncError> {
        let (tx, rx) = mpsc::sync_channel::<Result<(), String>>(1);
        let block = RcBlock::new(move |granted: Bool, err: *mut NSError| {
            let outcome = if granted.as_bool() {
                Ok(())
            } else if !err.is_null() {
                // SAFETY: Non-null `NSError` pointer provided by `Contacts.framework` for the
                // duration of this completion callback.
                let msg = unsafe { (&*err).to_string() };
                Err(msg)
            } else {
                Err("macOS Contacts permission denied".to_owned())
            };
            let _ = tx.send(outcome);
        });
        // SAFETY: `CNContactStore::new()` allocates a thread-safe store handle and
        // `requestAccessForEntityType:completionHandler:` retains/invokes the Objective-C block.
        unsafe {
            let store = CNContactStore::new();
            store.requestAccessForEntityType_completionHandler(CNEntityType::Contacts, &block);
        }
        match rx.recv_timeout(Duration::from_secs(30)) {
            Ok(Ok(())) => Ok(()),
            Ok(Err(msg)) => Err(SyncError::Auth(msg)),
            Err(_) => Err(SyncError::Auth(
                "timed out waiting for macOS Contacts permission prompt".to_owned(),
            )),
        }
    }

    pub(crate) fn check_authorization() -> Result<(), SyncError> {
        catch_objc("authorization check", || {
            // SAFETY: Class method on `CNContactStore` is documented thread-safe and takes a plain
            // `NSInteger` enum value with no borrowed pointers.
            let status =
                unsafe { CNContactStore::authorizationStatusForEntityType(CNEntityType::Contacts) };
            match status {
                CNAuthorizationStatus::Authorized | CNAuthorizationStatus::Limited => Ok(()),
                CNAuthorizationStatus::NotDetermined => request_contacts_access(),
                CNAuthorizationStatus::Denied => Err(SyncError::Auth(
                    "macOS Contacts access denied; enable ContactsCraft in System Settings > Privacy & Security > Contacts".to_owned(),
                )),
                CNAuthorizationStatus::Restricted => Err(SyncError::Auth(
                    "macOS Contacts access is restricted by system policy".to_owned(),
                )),
                _ => Err(SyncError::Auth(
                    "macOS Contacts permission not yet granted; allow ContactsCraft in System Settings > Privacy & Security > Contacts".to_owned(),
                )),
            }
        })
    }

    fn fetch_keys(include_notes: bool) -> Retained<NSArray<ProtocolObject<dyn CNKeyDescriptor>>> {
        // SAFETY: All imported `CNContact*Key` extern statics are valid immutable `NSString`
        // constants owned by Apple's `Contacts.framework`, and `NSString` conforms to
        // `CNKeyDescriptor`. Fetching the full property set prevents
        // `CNContactPropertyNotFetchedException` during `mutableCopy()` + `updateContact`.
        unsafe {
            let mut keys: Vec<&ProtocolObject<dyn CNKeyDescriptor>> = vec![
                ProtocolObject::from_ref(CNContactIdentifierKey),
                ProtocolObject::from_ref(CNContactTypeKey),
                ProtocolObject::from_ref(CNContactNamePrefixKey),
                ProtocolObject::from_ref(CNContactGivenNameKey),
                ProtocolObject::from_ref(CNContactMiddleNameKey),
                ProtocolObject::from_ref(CNContactFamilyNameKey),
                ProtocolObject::from_ref(CNContactPreviousFamilyNameKey),
                ProtocolObject::from_ref(CNContactNameSuffixKey),
                ProtocolObject::from_ref(CNContactNicknameKey),
                ProtocolObject::from_ref(CNContactPhoneticGivenNameKey),
                ProtocolObject::from_ref(CNContactPhoneticMiddleNameKey),
                ProtocolObject::from_ref(CNContactPhoneticFamilyNameKey),
                ProtocolObject::from_ref(CNContactPhoneticOrganizationNameKey),
                ProtocolObject::from_ref(CNContactOrganizationNameKey),
                ProtocolObject::from_ref(CNContactDepartmentNameKey),
                ProtocolObject::from_ref(CNContactJobTitleKey),
                ProtocolObject::from_ref(CNContactEmailAddressesKey),
                ProtocolObject::from_ref(CNContactPhoneNumbersKey),
                ProtocolObject::from_ref(CNContactPostalAddressesKey),
                ProtocolObject::from_ref(CNContactUrlAddressesKey),
                ProtocolObject::from_ref(CNContactDatesKey),
                ProtocolObject::from_ref(CNContactBirthdayKey),
                ProtocolObject::from_ref(CNContactNonGregorianBirthdayKey),
                ProtocolObject::from_ref(CNContactRelationsKey),
                ProtocolObject::from_ref(CNContactSocialProfilesKey),
                ProtocolObject::from_ref(CNContactInstantMessageAddressesKey),
                ProtocolObject::from_ref(CNContactImageDataAvailableKey),
                ProtocolObject::from_ref(CNContactImageDataKey),
                ProtocolObject::from_ref(CNContactThumbnailImageDataKey),
            ];
            if include_notes {
                keys.push(ProtocolObject::from_ref(CNContactNoteKey));
            }
            NSArray::from_slice(&keys)
        }
    }

    fn is_notes_entitlement_error(err: &NSError) -> bool {
        let mut current: Option<Retained<NSError>> = Some(err.copy());
        for _ in 0..8 {
            let Some(e) = current else {
                break;
            };
            let domain = e.domain().to_string();
            let code = e.code() as i64;
            if domain == "CNErrorDomain" && code == 102 {
                return true;
            }
            let text = e.to_string().to_ascii_lowercase();
            if text.contains("note") && (text.contains("entitlement") || text.contains("102")) {
                return true;
            }
            // SAFETY: Reading `NSUnderlyingErrorKey` from `NSError::userInfo`.
            let next = unsafe {
                e.userInfo()
                    .objectForKey(NSUnderlyingErrorKey)
                    .and_then(|obj| obj.downcast_ref::<NSError>().map(|ne| ne.copy()))
            };
            current = next;
        }
        false
    }

    fn classify_ns_error(err: &NSError) -> (String, i64, MacOsSaveErrorKind, String) {
        let top_domain = err.domain().to_string();
        let top_code = err.code() as i64;
        let top_msg = err.to_string();
        let mut current: Option<Retained<NSError>> = Some(err.copy());
        for _ in 0..8 {
            let Some(e) = current else {
                break;
            };
            let domain = e.domain().to_string();
            let code = e.code() as i64;
            let msg = e.to_string();
            let kind = classify_macos_save_error_with_text(&domain, code, &msg);
            if kind != MacOsSaveErrorKind::Other {
                return (domain, code, kind, msg);
            }
            // SAFETY: Reading `NSUnderlyingErrorKey` from `NSError::userInfo`.
            let next = unsafe {
                e.userInfo()
                    .objectForKey(NSUnderlyingErrorKey)
                    .and_then(|obj| obj.downcast_ref::<NSError>().map(|ne| ne.copy()))
            };
            current = next;
        }
        let kind = classify_macos_save_error_with_text(&top_domain, top_code, &top_msg);
        (top_domain, top_code, kind, top_msg)
    }

    fn list_containers(store: &CNContactStore) -> Result<Vec<BridgedContainer>, SyncError> {
        let default_id = catch_objc("defaultContainerIdentifier", || {
            // SAFETY: `defaultContainerIdentifier` is a read-only method returning a retained string.
            Ok(unsafe { store.defaultContainerIdentifier().to_string() })
        })
        .unwrap_or_default();

        // SAFETY: `containersMatchingPredicate_error(None)` is a standard read-only method on
        // `CNContactStore`; returned objects are retained.
        let ns_containers = unsafe {
            store
                .containersMatchingPredicate_error(None)
                .map_err(|err| SyncError::Io(format!("failed listing containers: {err}")))?
        };

        let mut out = Vec::with_capacity(ns_containers.count());
        for c in ns_containers.iter() {
            out.push(map_container(&c, &default_id));
        }
        Ok(out)
    }

    fn map_container(c: &CNContainer, default_id: &str) -> BridgedContainer {
        // SAFETY: Reading immutable value properties on a retained `CNContainer`.
        unsafe {
            let id = c.identifier().to_string();
            let name = c.name().to_string();
            let kind = ContainerKind::from_raw(c.r#type().0);
            BridgedContainer {
                is_default: !default_id.is_empty() && id == default_id,
                id,
                name,
                kind,
            }
        }
    }

    fn clean_label(label: Option<Retained<NSString>>, fallback: &str) -> String {
        let Some(raw) = label else {
            return fallback.to_owned();
        };
        // SAFETY: `localizedStringForLabel:` is a pure class method returning a retained string.
        let localized = unsafe { CNLabeledValue::<NSString>::localizedStringForLabel(&raw) };
        let s = localized.to_string();
        if s.trim().is_empty() {
            fallback.to_owned()
        } else {
            s
        }
    }

    fn opt_non_empty(s: String) -> Option<String> {
        let trimmed = s.trim();
        (!trimmed.is_empty()).then(|| trimmed.to_owned())
    }

    fn cn_contact_to_record(
        c: &CNContact,
        container: &BridgedContainer,
        include_notes: bool,
    ) -> RemoteContactRecord {
        // SAFETY: Every optional/entitled `CNContact` key is guarded by `isKeyAvailable` before
        // accessing its getter, and each returned Objective-C object is retained by `objc2`.
        unsafe {
            let remote_id = c.identifier().to_string();
            let first_name = c.givenName().to_string();
            let last_name = c.familyName().to_string();
            let nick_name = c
                .isKeyAvailable(CNContactNicknameKey)
                .then(|| opt_non_empty(c.nickname().to_string()))
                .flatten();
            let company = c
                .isKeyAvailable(CNContactOrganizationNameKey)
                .then(|| opt_non_empty(c.organizationName().to_string()))
                .flatten();
            let title = c
                .isKeyAvailable(CNContactJobTitleKey)
                .then(|| opt_non_empty(c.jobTitle().to_string()))
                .flatten();
            let notes = (include_notes && c.isKeyAvailable(CNContactNoteKey))
                .then(|| opt_non_empty(c.note().to_string()))
                .flatten();

            let emails: Vec<EmailEntry> = if c.isKeyAvailable(CNContactEmailAddressesKey) {
                c.emailAddresses()
                    .iter()
                    .filter_map(|item| {
                        let email = item.value().to_string();
                        (!email.trim().is_empty()).then(|| EmailEntry {
                            label: clean_label(item.label(), "Other"),
                            email: email.trim().to_owned(),
                        })
                    })
                    .collect()
            } else {
                Vec::new()
            };

            let phones: Vec<PhoneEntry> = if c.isKeyAvailable(CNContactPhoneNumbersKey) {
                c.phoneNumbers()
                    .iter()
                    .filter_map(|item| {
                        let number = item.value().stringValue().to_string();
                        (!number.trim().is_empty()).then(|| PhoneEntry {
                            label: clean_label(item.label(), "Mobile"),
                            number: number.trim().to_owned(),
                            country_code: None,
                        })
                    })
                    .collect()
            } else {
                Vec::new()
            };

            let addresses: Vec<AddressEntry> = if c.isKeyAvailable(CNContactPostalAddressesKey) {
                c.postalAddresses()
                    .iter()
                    .map(|item| {
                        let addr = item.value();
                        AddressEntry {
                            label: clean_label(item.label(), "Home"),
                            street: opt_non_empty(addr.street().to_string()),
                            city: opt_non_empty(addr.city().to_string()),
                            state: opt_non_empty(addr.state().to_string()),
                            zip: opt_non_empty(addr.postalCode().to_string()),
                            country: opt_non_empty(addr.country().to_string()),
                            formatted: None,
                        }
                    })
                    .collect()
            } else {
                Vec::new()
            };

            let birthday = c
                .isKeyAvailable(CNContactBirthdayKey)
                .then(|| {
                    c.birthday().and_then(|dc| {
                        let m = dc.month();
                        let d = dc.day();
                        let y = dc.year();
                        if (1..=12).contains(&m) && (1..=31).contains(&d) {
                            if (1..=9999).contains(&y) {
                                Some(format!("{y:04}-{m:02}-{d:02}"))
                            } else {
                                Some(format!("--{m:02}-{d:02}"))
                            }
                        } else {
                            None
                        }
                    })
                })
                .flatten();

            let image_available =
                c.isKeyAvailable(CNContactImageDataAvailableKey) && c.imageDataAvailable();
            let raw_photo = if image_available || !c.isKeyAvailable(CNContactImageDataAvailableKey)
            {
                let full = c
                    .isKeyAvailable(CNContactImageDataKey)
                    .then(|| c.imageData())
                    .flatten()
                    .filter(|d| !d.is_empty());
                full.or_else(|| {
                    c.isKeyAvailable(CNContactThumbnailImageDataKey)
                        .then(|| c.thumbnailImageData())
                        .flatten()
                        .filter(|d| !d.is_empty())
                })
            } else {
                None
            };
            let (avatar_bytes, avatar_hash) = raw_photo
                .map(|data| {
                    let bytes = data.to_vec();
                    let hash = hex::encode(Sha256::digest(&bytes));
                    (Some(bytes), Some(hash))
                })
                .unwrap_or((None, None));

            let mut metadata = BTreeMap::new();
            metadata.insert("container_id".to_owned(), container.id.clone());
            metadata.insert(
                "container_label".to_owned(),
                container_display_label(container),
            );

            RemoteContactRecord {
                provider: Some(ProviderKind::MacOs),
                remote_id,
                etag: None,
                deleted: false,
                first_name,
                last_name,
                nick_name,
                company,
                title,
                emails,
                phones,
                addresses,
                birthday,
                notes,
                group_refs: Vec::new(),
                raw_vcard: None,
                avatar_bytes,
                avatar_hash,
                updated_at: None,
                metadata,
            }
        }
    }

    fn enumerate_contacts(
        store: &CNContactStore,
        predicate: Option<&NSPredicate>,
        keys: &NSArray<ProtocolObject<dyn CNKeyDescriptor>>,
    ) -> Result<Vec<Retained<CNContact>>, (bool, SyncError)> {
        match objc2::exception::catch(std::panic::AssertUnwindSafe(|| {
            let collected: RefCell<Vec<Retained<CNContact>>> = RefCell::new(Vec::new());
            // SAFETY: `CNContactFetchRequest` with `setUnifyResults(false)` returns ununified
            // per-container records safe for `mutableCopy()` + `updateContact`.
            let (ok, err_out) = unsafe {
                let req = CNContactFetchRequest::initWithKeysToFetch(
                    CNContactFetchRequest::alloc(),
                    keys,
                );
                req.setUnifyResults(false);
                req.setPredicate(predicate);
                let block = StackBlock::new(|c_ptr: NonNull<CNContact>, _stop: NonNull<Bool>| {
                    // SAFETY: Pointer is valid for the duration of the callback; `retain` extends
                    // ownership into `collected`.
                    if let Some(retained) = Retained::retain(c_ptr.as_ptr()) {
                        collected.borrow_mut().push(retained);
                    }
                });
                let mut err: Option<Retained<NSError>> = None;
                let success = store.enumerateContactsWithFetchRequest_error_usingBlock(
                    &req,
                    Some(&mut err),
                    &block,
                );
                (success, err)
            };
            if ok {
                Ok(collected.into_inner())
            } else if let Some(err) = err_out {
                let retry_without_notes = is_notes_entitlement_error(&err);
                Err((
                    retry_without_notes,
                    SyncError::Io(format!("macOS Contacts fetch failed: {err}")),
                ))
            } else {
                Err((
                    false,
                    SyncError::Io("macOS Contacts fetch failed with unknown error".to_owned()),
                ))
            }
        })) {
            Ok(res) => res,
            Err(exc) => {
                let detail = exc.map_or_else(|| "unknown exception".to_owned(), |e| e.to_string());
                Err((
                    true,
                    SyncError::Io(format!("macOS Contacts fetch exception: {detail}")),
                ))
            }
        }
    }

    fn fetch_group_member_ids(store: &CNContactStore, group_id: &NSString) -> Vec<String> {
        // SAFETY: `CNContactIdentifierKey` is a valid `CNKeyDescriptor` static and predicate is
        // scoped to a valid `NSString` group identifier.
        unsafe {
            let keys = NSArray::from_slice(&[ProtocolObject::from_ref(CNContactIdentifierKey)]);
            let pred = CNContact::predicateForContactsInGroupWithIdentifier(group_id);
            enumerate_contacts(store, Some(&pred), &keys)
                .map(|arr| arr.iter().map(|c| c.identifier().to_string()).collect())
                .unwrap_or_default()
        }
    }

    fn fetch_container_contacts(
        store: &CNContactStore,
        container_id: &str,
        keys: &NSArray<ProtocolObject<dyn CNKeyDescriptor>>,
    ) -> Result<Vec<Retained<CNContact>>, (bool, SyncError)> {
        let ns_id = NSString::from_str(container_id);
        // SAFETY: Valid `NSString` container identifier predicate.
        let pred = unsafe { CNContact::predicateForContactsInContainerWithIdentifier(&ns_id) };
        enumerate_contacts(store, Some(&pred), keys)
    }

    fn fetch_contact_by_identifier(
        store: &CNContactStore,
        remote_id: &str,
        keys: &NSArray<ProtocolObject<dyn CNKeyDescriptor>>,
    ) -> Result<Option<Retained<CNContact>>, (bool, SyncError)> {
        let ns_id = NSString::from_str(remote_id);
        let id_arr = NSArray::from_retained_slice(&[ns_id]);
        // SAFETY: Valid `NSArray<NSString>` identifiers predicate.
        let pred = unsafe { CNContact::predicateForContactsWithIdentifiers(&id_arr) };
        let list = enumerate_contacts(store, Some(&pred), keys)?;
        Ok(list.into_iter().next())
    }

    pub(crate) fn pull_blocking(
        enabled_cloud_providers: &HashSet<String>,
    ) -> Result<PullResult, SyncError> {
        catch_objc("pull", || pull_blocking_inner(enabled_cloud_providers))
    }

    fn pull_blocking_inner(
        enabled_cloud_providers: &HashSet<String>,
    ) -> Result<PullResult, SyncError> {
        check_authorization()?;
        // SAFETY: `CNContactStore::new()` allocates a thread-safe store handle.
        let store = unsafe { CNContactStore::new() };
        let containers = list_containers(&store)?;
        let mut include_notes = true;
        let mut keys = fetch_keys(true);
        let mut seen_ids: HashSet<String> = HashSet::new();
        let mut records = Vec::new();

        for container in &containers {
            if should_skip_mirrored_container(container, enabled_cloud_providers) {
                continue;
            }
            let list = match fetch_container_contacts(&store, &container.id, &keys) {
                Ok(list) => list,
                Err((true, _)) if include_notes => {
                    include_notes = false;
                    keys = fetch_keys(false);
                    fetch_container_contacts(&store, &container.id, &keys).map_err(|(_, e)| e)?
                }
                Err((_, err)) => return Err(err),
            };
            for contact in list.iter() {
                if let Ok(rec) = catch_objc("convert contact", || {
                    Ok(cn_contact_to_record(contact, container, include_notes))
                }) && seen_ids.insert(rec.remote_id.clone())
                {
                    records.push(rec);
                }
            }
        }

        let mut seen_group_ids: HashSet<String> = HashSet::new();
        let mut groups = Vec::new();
        for container in &containers {
            if should_skip_mirrored_container(container, enabled_cloud_providers)
                || is_read_only_container(container)
            {
                continue;
            }
            let cid = container.id.clone();
            let batch = catch_objc("fetch groups", || {
                let ns_cid = NSString::from_str(&cid);
                // SAFETY: Valid `NSString` container identifier predicate for read-only group fetch.
                let out = unsafe {
                    let pred = CNGroup::predicateForGroupsInContainerWithIdentifier(&ns_cid);
                    store
                        .groupsMatchingPredicate_error(Some(&pred))
                        .map(|arr| {
                            arr.iter()
                                .map(|g: Retained<CNGroup>| {
                                    let gid = g.identifier();
                                    let member_remote_ids = fetch_group_member_ids(&store, &gid);
                                    contactscraft_sync::RemoteGroupRecord {
                                        remote_id: gid.to_string(),
                                        name: g.name().to_string(),
                                        member_remote_ids,
                                    }
                                })
                                .collect::<Vec<_>>()
                        })
                        .unwrap_or_default()
                };
                Ok(out)
            })
            .unwrap_or_default();
            for grp in batch {
                if seen_group_ids.insert(grp.remote_id.clone()) {
                    groups.push(grp);
                }
            }
        }

        Ok(PullResult {
            records,
            deleted_remote_ids: Vec::new(),
            next_sync_token: None,
            groups,
        })
    }

    fn cn_general_label(label: &str) -> Retained<NSString> {
        let low = label.trim().to_ascii_lowercase();
        // SAFETY: `CNLabel*` statics are immutable constants owned by Apple's `Contacts.framework`.
        unsafe {
            match low.as_str() {
                "work" => CNLabelWork.copy(),
                "home" => CNLabelHome.copy(),
                "other" => CNLabelOther.copy(),
                _ => NSString::from_str(label),
            }
        }
    }

    fn cn_phone_label(label: &str) -> Retained<NSString> {
        let low = label.trim().to_ascii_lowercase();
        // SAFETY: `CNLabel*` statics are immutable constants owned by Apple's `Contacts.framework`.
        unsafe {
            match low.as_str() {
                "mobile" | "cell" => CNLabelPhoneNumberMobile.copy(),
                "main" => CNLabelPhoneNumberMain.copy(),
                _ => cn_general_label(label),
            }
        }
    }

    fn apply_fields(
        mutable: &CNMutableContact,
        contact: &CanonicalContact,
        include_notes: bool,
        update_photo: bool,
    ) {
        // SAFETY: `mutable` is a freshly allocated or exclusively owned `CNMutableContact`
        // accessed on a single thread; all setters copy their `NSString` / `NSArray` arguments.
        unsafe {
            mutable.setGivenName(&NSString::from_str(&contact.first_name));
            mutable.setFamilyName(&NSString::from_str(&contact.last_name));
            mutable.setNickname(&NSString::from_str(
                contact.nick_name.as_deref().unwrap_or(""),
            ));
            mutable.setOrganizationName(&NSString::from_str(
                contact.company.as_deref().unwrap_or(""),
            ));
            mutable.setJobTitle(&NSString::from_str(contact.title.as_deref().unwrap_or("")));
            if include_notes
                && mutable.isKeyAvailable(CNContactNoteKey)
                && let Some(notes) = contact.notes.as_deref()
            {
                mutable.setNote(&NSString::from_str(notes));
            }

            let emails: Vec<Retained<CNLabeledValue<NSString>>> = contact
                .emails
                .iter()
                .map(|e| {
                    let lbl = cn_general_label(&e.label);
                    let val = NSString::from_str(&e.email);
                    CNLabeledValue::labeledValueWithLabel_value(Some(&lbl), &*val)
                })
                .collect();
            let email_arr = NSArray::from_retained_slice(&emails);
            mutable.setEmailAddresses(&email_arr);

            let phones: Vec<Retained<CNLabeledValue<CNPhoneNumber>>> = contact
                .phones
                .iter()
                .map(|p| {
                    let lbl = cn_phone_label(&p.label);
                    let num = CNPhoneNumber::initWithStringValue(
                        CNPhoneNumber::alloc(),
                        &NSString::from_str(&p.number),
                    );
                    CNLabeledValue::labeledValueWithLabel_value(Some(&lbl), &*num)
                })
                .collect();
            let phone_arr = NSArray::from_retained_slice(&phones);
            mutable.setPhoneNumbers(&phone_arr);

            let addrs: Vec<Retained<CNLabeledValue<CNPostalAddress>>> = contact
                .addresses
                .iter()
                .filter(|a| {
                    [&a.street, &a.city, &a.state, &a.zip, &a.country]
                        .iter()
                        .any(|part| part.as_deref().is_some_and(|s| !s.trim().is_empty()))
                })
                .map(|a| {
                    let pa = CNMutablePostalAddress::new();
                    pa.setStreet(&NSString::from_str(a.street.as_deref().unwrap_or("")));
                    pa.setCity(&NSString::from_str(a.city.as_deref().unwrap_or("")));
                    pa.setState(&NSString::from_str(a.state.as_deref().unwrap_or("")));
                    pa.setPostalCode(&NSString::from_str(a.zip.as_deref().unwrap_or("")));
                    pa.setCountry(&NSString::from_str(a.country.as_deref().unwrap_or("")));
                    let lbl = cn_general_label(&a.label);
                    let immutable: Retained<CNPostalAddress> = Retained::into_super(pa);
                    CNLabeledValue::labeledValueWithLabel_value(Some(&lbl), &*immutable)
                })
                .collect();
            let addr_arr = NSArray::from_retained_slice(&addrs);
            mutable.setPostalAddresses(&addr_arr);

            match contact
                .birthday
                .as_deref()
                .and_then(parse_birthday_components)
            {
                Some(dc) => mutable.setBirthday(Some(&dc)),
                None => mutable.setBirthday(None),
            }

            if update_photo
                && let Some(bytes) = contact.avatar_bytes.as_deref()
                && mutable.isKeyAvailable(CNContactImageDataKey)
            {
                let data = NSData::with_bytes(bytes);
                mutable.setImageData(Some(&data));
            }
        }
    }

    fn parse_birthday_components(bday: &str) -> Option<Retained<NSDateComponents>> {
        let trimmed = bday.trim();
        let dc = NSDateComponents::new();
        if let Some(rest) = trimmed.strip_prefix("--") {
            let (m_str, d_str) = rest.split_once('-')?;
            let month = m_str.parse::<isize>().ok()?;
            let day = d_str.parse::<isize>().ok()?;
            if !(1..=12).contains(&month) || !(1..=31).contains(&day) {
                return None;
            }
            dc.setMonth(month);
            dc.setDay(day);
        } else {
            let parts: Vec<&str> = trimmed.split('-').collect();
            if parts.len() != 3 {
                return None;
            }
            let year = parts[0].parse::<isize>().ok()?;
            let month = parts[1].parse::<isize>().ok()?;
            let day = parts[2].parse::<isize>().ok()?;
            if !(1..=12).contains(&month) || !(1..=31).contains(&day) {
                return None;
            }
            dc.setYear(year);
            dc.setMonth(month);
            dc.setDay(day);
        }
        // SAFETY: `NSCalendarIdentifierGregorian` is a valid Foundation constant.
        let cal = unsafe { NSCalendar::calendarWithIdentifier(NSCalendarIdentifierGregorian) };
        if let Some(c) = cal {
            dc.setCalendar(Some(&c));
        }
        Some(dc)
    }

    fn map_save_error_to_push(remote_id: String, err: &NSError) -> Result<PushResult, SyncError> {
        let (domain, code, kind, msg) = classify_ns_error(err);
        if let Some(reason) = skip_reason_label(kind) {
            return Ok(PushResult {
                remote_id,
                etag: None,
                raw_vcard: None,
                conflict: false,
                synced_avatar_hash: None,
                skipped: true,
                skip_reason: Some(reason.to_owned()),
                metadata: BTreeMap::new(),
            });
        }
        Err(SyncError::Io(format!(
            "macOS Contacts save failed ({domain} {code}): {msg}"
        )))
    }

    fn normalized_name_pair(first: &str, last: &str) -> (String, String) {
        (
            first.trim().to_ascii_lowercase(),
            last.trim().to_ascii_lowercase(),
        )
    }

    fn cn_contact_matches_canonical(existing: &CNContact, target: &CanonicalContact) -> bool {
        // SAFETY: Keys used here are always included in `fetch_keys`.
        unsafe {
            let target_emails: HashSet<String> = target
                .emails
                .iter()
                .map(|e| normalize_email(&e.email))
                .filter(|s| !s.is_empty())
                .collect();
            if !target_emails.is_empty() && existing.isKeyAvailable(CNContactEmailAddressesKey) {
                for item in existing.emailAddresses().iter() {
                    let norm = normalize_email(&item.value().to_string());
                    if !norm.is_empty() && target_emails.contains(&norm) {
                        return true;
                    }
                }
            }
            let (tf, tl) = normalized_name_pair(&target.first_name, &target.last_name);
            let (ef, el) = normalized_name_pair(
                &existing.givenName().to_string(),
                &existing.familyName().to_string(),
            );
            let names_ok = (tf.is_empty() && tl.is_empty())
                || (ef.is_empty() && el.is_empty())
                || (tf == ef && tl == el)
                || ((!tl.is_empty() && tl == el)
                    && (tf.is_empty()
                        || ef.is_empty()
                        || tf.starts_with(&ef)
                        || ef.starts_with(&tf)));
            let target_phones: HashSet<String> = target
                .phones
                .iter()
                .flat_map(|p| phone_match_keys(&p.number, p.country_code.as_deref()))
                .collect();
            if names_ok
                && !target_phones.is_empty()
                && existing.isKeyAvailable(CNContactPhoneNumbersKey)
            {
                for item in existing.phoneNumbers().iter() {
                    for key in phone_match_keys(&item.value().stringValue().to_string(), None) {
                        if target_phones.contains(&key) {
                            return true;
                        }
                    }
                }
            }
            !tf.is_empty() && !tl.is_empty() && tf == ef && tl == el
        }
    }

    fn save_updated_contact(
        store: &CNContactStore,
        existing: &CNContact,
        contact: &CanonicalContact,
        include_notes: bool,
        update_photo: bool,
    ) -> Result<PushResult, SyncError> {
        // SAFETY: `CNContactIdentifierKey` is always included in `fetch_keys`.
        let rid = unsafe { existing.identifier().to_string() };
        let mutable: Retained<CNMutableContact> = existing.mutableCopy();
        apply_fields(&mutable, contact, include_notes, update_photo);
        // SAFETY: `CNSaveRequest` owns the queued update until `executeSaveRequest_error`.
        let res = unsafe {
            let req = CNSaveRequest::new();
            req.updateContact(&mutable);
            store.executeSaveRequest_error(&req)
        };
        match res {
            Ok(()) => Ok(PushResult {
                remote_id: rid,
                etag: None,
                raw_vcard: None,
                conflict: false,
                synced_avatar_hash: contact.avatar_hash.clone(),
                skipped: false,
                skip_reason: None,
                metadata: BTreeMap::new(),
            }),
            Err(err) => {
                if include_notes
                    && (is_notes_entitlement_error(&err)
                        || classify_ns_error(&err).2
                            == MacOsSaveErrorKind::MirroredOrFaultingContainer)
                {
                    let no_note_keys = fetch_keys(false);
                    if let Ok(Some(refetched)) =
                        fetch_contact_by_identifier(store, &rid, &no_note_keys)
                    {
                        return save_updated_contact(
                            store,
                            &refetched,
                            contact,
                            false,
                            update_photo,
                        );
                    }
                }
                map_save_error_to_push(rid, &err)
            }
        }
    }

    pub(crate) fn push_blocking(
        enabled_cloud_providers: &HashSet<String>,
        contact: &CanonicalContact,
        existing_id: Option<&str>,
        existing_avatar_hash: Option<&str>,
    ) -> Result<PushResult, SyncError> {
        catch_objc("push", || {
            push_blocking_inner(
                enabled_cloud_providers,
                contact,
                existing_id,
                existing_avatar_hash,
            )
        })
    }

    fn push_blocking_inner(
        enabled_cloud_providers: &HashSet<String>,
        contact: &CanonicalContact,
        existing_id: Option<&str>,
        existing_avatar_hash: Option<&str>,
    ) -> Result<PushResult, SyncError> {
        check_authorization()?;
        // SAFETY: `CNContactStore::new()` allocates a thread-safe store handle.
        let store = unsafe { CNContactStore::new() };
        let mut include_notes = true;
        let mut keys = fetch_keys(true);
        let update_photo = existing_id.is_none()
            || contact
                .avatar_hash
                .as_deref()
                .is_some_and(|h| existing_avatar_hash != Some(h));

        if let Some(rid) = existing_id.filter(|s| !s.is_empty()) {
            let maybe_existing = match fetch_contact_by_identifier(&store, rid, &keys) {
                Ok(c) => c,
                Err((true, _)) => {
                    include_notes = false;
                    keys = fetch_keys(false);
                    fetch_contact_by_identifier(&store, rid, &keys).map_err(|(_, e)| e)?
                }
                Err((_, err)) => return Err(err),
            };
            if let Some(existing) = maybe_existing {
                return save_updated_contact(
                    &store,
                    &existing,
                    contact,
                    include_notes,
                    update_photo,
                );
            }
        }

        let containers = list_containers(&store)?;
        let Some(target) = select_primary_write_container(&containers, enabled_cloud_providers)
        else {
            return Ok(PushResult {
                remote_id: String::new(),
                etag: None,
                raw_vcard: None,
                conflict: false,
                synced_avatar_hash: None,
                skipped: true,
                skip_reason: Some("no_writable_primary_container".to_owned()),
                metadata: BTreeMap::new(),
            });
        };

        // Match existing contact in target container before creating to avoid duplicates.
        let existing_in_container = match fetch_container_contacts(&store, &target.id, &keys) {
            Ok(list) => list,
            Err((true, _)) if include_notes => {
                include_notes = false;
                keys = fetch_keys(false);
                fetch_container_contacts(&store, &target.id, &keys).map_err(|(_, e)| e)?
            }
            Err((_, err)) => return Err(err),
        };
        if let Some(matched) = existing_in_container
            .into_iter()
            .find(|c| cn_contact_matches_canonical(c, contact))
        {
            return save_updated_contact(&store, &matched, contact, include_notes, true);
        }

        let mut try_notes = include_notes;
        loop {
            // SAFETY: Allocates an unattached `CNMutableContact`, populates it, and saves into an
            // explicit verified primary container identifier (never `None`).
            let (res, new_id) = unsafe {
                let mutable = CNMutableContact::new();
                apply_fields(&mutable, contact, try_notes, true);
                let req = CNSaveRequest::new();
                let ns_container = NSString::from_str(&target.id);
                req.addContact_toContainerWithIdentifier(&mutable, Some(&ns_container));
                let save_res = store.executeSaveRequest_error(&req);
                let id = mutable.identifier().to_string();
                (save_res, id)
            };
            match res {
                Ok(()) => {
                    let mut metadata = BTreeMap::new();
                    metadata.insert("container_id".to_owned(), target.id.clone());
                    metadata.insert(
                        "container_label".to_owned(),
                        container_display_label(&target),
                    );
                    return Ok(PushResult {
                        remote_id: new_id,
                        etag: None,
                        raw_vcard: None,
                        conflict: false,
                        synced_avatar_hash: contact.avatar_hash.clone(),
                        skipped: false,
                        skip_reason: None,
                        metadata,
                    });
                }
                Err(err)
                    if try_notes
                        && (is_notes_entitlement_error(&err)
                            || classify_ns_error(&err).2
                                == MacOsSaveErrorKind::MirroredOrFaultingContainer) =>
                {
                    try_notes = false;
                }
                Err(err) => return map_save_error_to_push(String::new(), &err),
            }
        }
    }

    pub(crate) fn delete_blocking(remote_id: &str) -> Result<bool, SyncError> {
        catch_objc("delete", || delete_blocking_inner(remote_id))
    }

    fn delete_blocking_inner(remote_id: &str) -> Result<bool, SyncError> {
        check_authorization()?;
        // SAFETY: `CNContactStore::new()` allocates a thread-safe store handle.
        let store = unsafe { CNContactStore::new() };
        let keys = fetch_keys(false);
        let existing = match fetch_contact_by_identifier(&store, remote_id, &keys) {
            Ok(Some(c)) => c,
            Ok(None) => return Ok(true),
            Err((_, err)) => return Err(err),
        };
        let mutable: Retained<CNMutableContact> = existing.mutableCopy();
        // SAFETY: `CNSaveRequest` owns the queued delete until `executeSaveRequest_error`.
        let res = unsafe {
            let req = CNSaveRequest::new();
            req.deleteContact(&mutable);
            store.executeSaveRequest_error(&req)
        };
        match res {
            Ok(()) => Ok(true),
            Err(err) => {
                let (domain, code, kind, msg) = classify_ns_error(&err);
                match kind {
                    MacOsSaveErrorKind::RecordNotFound => Ok(true),
                    MacOsSaveErrorKind::SkippedReadOnly
                    | MacOsSaveErrorKind::ReadOnlyContainer
                    | MacOsSaveErrorKind::MirroredOrFaultingContainer => Ok(false),
                    MacOsSaveErrorKind::Other => Err(SyncError::Io(format!(
                        "macOS Contacts delete failed ({domain} {code}): {msg}"
                    ))),
                }
            }
        }
    }
}
