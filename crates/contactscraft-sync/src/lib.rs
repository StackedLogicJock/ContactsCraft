//! Async sync connectors (Google People API, Apple iCloud CardDAV, Microsoft 365 Graph API),
//! OAuth2 PKCE loopback flow, photo preparation, and 3-way baseline `HubSyncEngine`.

pub mod google;
pub mod hub;
pub mod icloud;
pub mod m365;
pub mod oauth;
pub mod photo;
pub mod types;

pub use google::{
    GOOGLE_BATCH_CREATE_CHUNK_SIZE, GOOGLE_BATCH_DELETE_CHUNK_SIZE, GOOGLE_BATCH_UPDATE_CHUNK_SIZE,
    GOOGLE_PEOPLE_API_BASE, GOOGLE_PERSON_FIELDS, GoogleConnector,
    canonical_to_google_person_payload, extract_google_contact_source_etag,
    find_existing_google_match, is_system_group_resource, person_json_to_record,
};
pub use hub::{HubState, HubSyncEngine, SyncRunParams};
pub use icloud::{ICLOUD_CARDDAV_BASE, ICloudConnector};
pub use m365::{
    GRAPH_API_BASE, M365Connector, canonical_to_graph_payload, find_existing_m365_match,
    graph_json_to_record,
};
pub use oauth::{
    LoopbackOAuthListener, PkcePair, TokenExchangeParams, build_google_auth_url,
    build_m365_auth_url, build_oauth_http_client, build_sync_http_client, exchange_oauth_code,
    fetch_oauth_email, oauth_token_url, refresh_oauth_token,
};
pub use photo::{
    ICLOUD_MAX_PHOTO_BYTES, M365_JPEG_QUALITY, M365_MAX_PHOTO_DIMENSION, compute_photo_sha256,
    prepare_icloud_photo_jpeg, prepare_m365_photo_jpeg,
};
pub use types::{
    AccountSyncReport, BoxFuture, ProviderClient, ProviderCredentials, PullResult, PushResult,
    RemoteContactRecord, RemoteGroupRecord, SyncConnector, SyncCycleReport, SyncError, V1Provider,
};
