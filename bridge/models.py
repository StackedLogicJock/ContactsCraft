from typing import Any, Dict, List, Literal, Optional, Union
from uuid import UUID, uuid4
from pydantic import BaseModel, EmailStr, Field

ProviderType = Literal["macos", "icloud", "google", "m365", "local"]
GroupProviderType = Literal["all", "macos", "icloud", "google", "m365", "local"]
GroupOriginType = Literal["local", "sync", "import"]
BackupProvider = Literal["macos", "icloud", "google", "m365", "unified"]
BackupReason = Literal["pre_sync", "pre_merge", "pre_import", "manual"]
SyncDirection = Literal["two_way", "pull_only", "push_only", "pull", "push"]
ContactProfile = Literal["shared", "work", "personal"]
AccountProfile = Literal["all", "work", "personal"]


class ProviderLink(BaseModel):
    provider: ProviderType
    remote_id: str
    etag: Optional[str] = None
    last_synced_hash: Optional[str] = None
    last_synced_avatar_hash: Optional[str] = None
    last_pushed_photo_hash: Optional[str] = None
    last_pushed_at: Optional[float] = None
    raw_vcard: Optional[str] = None
    read_only: bool = False
    read_only_reason: Optional[str] = None
    metadata: Dict[str, Any] = Field(default_factory=dict)


class AddressEntry(BaseModel):
    label: str  # e.g., "Work", "Home"
    street: Optional[str] = None
    city: Optional[str] = None
    state: Optional[str] = None
    zip: Optional[str] = None
    country: Optional[str] = None
    formatted: Optional[str] = None


class PhoneEntry(BaseModel):
    label: str  # e.g., "Mobile", "Work"
    number: str
    country_code: Optional[str] = None


class EmailEntry(BaseModel):
    label: str  # e.g., "Work", "Home"
    email: EmailStr


class ContactGroup(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    name: str
    origin: GroupOriginType = "local"
    provider: GroupProviderType = "all"
    remote_id: Optional[str] = None
    remote_ids: Dict[str, str] = Field(default_factory=dict)
    members: List[UUID] = Field(default_factory=list)


class DeletedGroupTombstone(BaseModel):
    group_id: str
    name: str
    origin: GroupOriginType = "local"
    provider: GroupProviderType = "all"
    remote_ids: Dict[str, str] = Field(default_factory=dict)
    deleted_provider_ids: Dict[str, str] = Field(default_factory=dict)
    deleted_at: str


class CreateGroupRequest(BaseModel):
    name: str
    origin: GroupOriginType = "local"
    provider: GroupProviderType = "all"
    member_ids: List[str] = Field(default_factory=list)


class UpdateGroupRequest(BaseModel):
    name: Optional[str] = None
    provider: Optional[GroupProviderType] = None
    member_ids: Optional[List[str]] = None


class SmartFilterRule(BaseModel):
    field: Literal[
        "provider",
        "group",
        "tag",
        "phone",
        "email",
        "company",
        "notes",
        "name",
        "title",
        "pinned",
    ]
    operator: Literal[
        "is",
        "is_not",
        "contains",
        "not_contains",
        "is_empty",
        "is_not_empty",
    ]
    value: str = ""


class SmartFilter(BaseModel):
    id: str = Field(default_factory=lambda: str(uuid4()))
    name: str
    match_mode: Literal["all", "any"] = "all"
    rules: List[SmartFilterRule] = Field(default_factory=list)


class CanonicalContact(BaseModel):
    id: UUID = Field(default_factory=uuid4)
    first_name: str
    last_name: str
    nick_name: Optional[str] = None
    company: Optional[str] = None
    title: Optional[str] = None
    emails: List[EmailEntry] = Field(default_factory=list)
    phones: List[PhoneEntry] = Field(default_factory=list)
    addresses: List[AddressEntry] = Field(default_factory=list)
    groups: List[UUID] = Field(default_factory=list)
    profile: ContactProfile = "shared"
    tags: List[str] = Field(
        default_factory=list,
        description="Deprecated; use unified groups instead.",
    )
    notes: Optional[str] = None
    raw_vcard: Optional[str] = None
    etag: Optional[str] = None
    last_modified: Optional[float] = None
    updated_at: Optional[float] = None
    last_pushed_at: Optional[float] = None
    is_unsynced: bool = False
    source_accounts: Dict[str, str] = Field(default_factory=dict)  # provider_id -> external_id
    pinned: bool = False
    photo_url: Optional[str] = None
    avatar_url: Optional[str] = None
    avatar_hash: Optional[str] = None
    avatar_source: Optional[str] = None
    avatar_width: Optional[int] = None
    avatar_height: Optional[int] = None
    links: Dict[str, ProviderLink] = Field(default_factory=dict)
    dirty_providers: List[str] = Field(default_factory=list)
    create_in_providers: List[str] = Field(default_factory=list)


class DeletedContactTombstone(BaseModel):
    contact_id: str
    display_name: Optional[str] = None
    first_name: Optional[str] = None
    last_name: Optional[str] = None
    company: Optional[str] = None
    emails: List[str] = Field(default_factory=list)
    phones: List[str] = Field(default_factory=list)
    provider_ids: Dict[str, str] = Field(default_factory=dict)
    links: Dict[str, ProviderLink] = Field(default_factory=dict)
    deleted_provider_ids: Dict[str, str] = Field(default_factory=dict)
    deleted_at: str
    snapshot: Optional[Dict[str, Any]] = None


class DuplicateCluster(BaseModel):
    cluster_id: UUID = Field(default_factory=uuid4)
    contacts: List[UUID]
    confidence: float
    reason: str


class IgnoreDuplicateRequest(BaseModel):
    contact_ids: List[str]


class BackupEntry(BaseModel):
    id: str
    provider: BackupProvider
    reason: BackupReason
    filename: str
    path: str
    created_at: str
    contact_count: int
    size_bytes: int


class RestoreBackupRequest(BaseModel):
    provider: BackupProvider
    filename: str
    mode: Literal["local_only", "push_to_cloud"] = "local_only"


class BackupSettings(BaseModel):
    retention_count: int = 30
    auto_backup_before_sync: bool = True
    backup_dir: str = "~/Backups/Contacts"


class SyncStatus(BaseModel):
    provider_id: str
    last_sync_token: Optional[str] = None
    last_sync_timestamp: float
    status: str = "idle"


class BridgedContainer(BaseModel):
    identifier: str
    name: str
    raw_name: Optional[str] = None
    type: Literal["local", "carddav", "exchange", "unassigned"] = "unassigned"
    contact_count: int = 0
    provider_hint: Optional[str] = None
    display_label: Optional[str] = None
    is_default: bool = False
    is_empty: bool = False


class AccountConfig(BaseModel):
    id: str  # e.g., "google", "icloud", "m365"
    name: str
    type: str
    credentials: Dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True
    paused: Optional[bool] = None
    sync_direction: SyncDirection = "two_way"
    auto_sync_minutes: int = 15
    push_icloud_contacts: bool = False
    account_profile: AccountProfile = "all"
    scoped_groups: List[str] = Field(default_factory=list)
    last_error: Optional[str] = None
    status: Optional[Literal["healthy", "paused", "error"]] = None
    credentials_present: Optional[bool] = None
    credentials_expired: Optional[bool] = None
    stats: Dict[str, int] = Field(
        default_factory=lambda: {"pulled": 0, "pushed": 0, "conflicts": 0, "deleted": 0}
    )
    bridged_containers: List[BridgedContainer] = Field(default_factory=list)
