from datetime import datetime
from typing import Literal
from unicodedata import normalize
from urllib.parse import urlparse

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ConfigView(BaseModel):
    allowed_roots: list[str]
    workspace_presets: dict[str, str]
    max_upload_bytes: int = 10 * 1024 * 1024
    upload_allowed_extensions: list[str] = Field(default_factory=list)
    dictation_enabled: bool = False
    codex_history_enabled: bool = False
    claude_history_enabled: bool = False
    host_observability_enabled: bool = False
    rate_limit_fresh_enabled: bool = False
    session_usage_enabled: bool = False
    session_timeline_enabled: bool = False
    opencode_history_enabled: bool = False
    resource_refresh_enabled: bool = False
    orphan_control_enabled: bool = False
    # Enunciazione di fatto per la vista admin ("Audit"): quali funzioni
    # opzionali sono accese ora, mai un confronto con un'attesa. `None` per
    # i ruoli non-admin (nessuna esposizione), mai un dizionario parziale.
    optional_features: dict[str, bool] | None = None


class SessionView(BaseModel):
    id: str
    name: str
    attached: bool
    windows: int
    current_command: str
    activity_at: datetime
    hidden: bool = False
    # Profilo di avvio della sessione (es. "opencode_yolo"), persistito dal
    # backend e filtrato alle sole sessioni vive. `None` se ignoto.
    profile: str | None = None
    # Directory corrente del pane attivo; `None` se non disponibile.
    path: str | None = None


class SessionList(BaseModel):
    sessions: list[SessionView]


class SessionVisibilityInput(BaseModel):
    hidden: bool


class AgentStatusView(BaseModel):
    session_id: str
    provider: Literal["codex", "claude", "antigravity", "opencode"]
    state: Literal[
        "active",
        "idle",
        "waiting_input",
        "waiting_authorization",
        "unknown",
    ]
    detail: str
    permission_state: Literal[
        "restricted",
        "standard",
        "elevated",
        "bypass",
        "plan",
        "ask",
        "auto",
        "manual",
        "accept_edits",
        "dont_ask",
        "unknown",
    ]
    permission_detail: str
    context_used_percent: float | None = Field(default=None, ge=0, le=100)
    summary: str | None = None
    # Modello in uso, disponibile solo per OpenCode (letto dal suo DB
    # SQLite locale). `None` per gli altri provider: nessuna fonte
    # affidabile, mai un placeholder.
    model: str | None = None
    # Subagent live (tool "Agent(...)") rilevati nel pannello del footer di
    # Claude Code: 0 per gli altri provider o quando nessun subagent è in
    # esecuzione. Segnale live sul pane, non lo storico di
    # session_usage_service/session_timeline_service (collector opzionale).
    subagent_count: int = Field(default=0, ge=0)
    # Timestamp dell'ultimo cambiamento *reale* del contenuto del pane
    # (digest SHA-256 in AgentStatusService.classify, non il
    # session_activity di tmux che si aggiorna solo sull'input del client).
    # `None` quando non c'è uno status classificato (sessione non-agentica o
    # output non disponibile): in quel caso il frontend fa fallback su
    # SessionView.activity_at.
    content_changed_at: datetime | None = None


class AgentStatusList(BaseModel):
    statuses: list[AgentStatusView]


class ClaudeHistoryMessageView(BaseModel):
    id: str
    role: Literal["user", "assistant"]
    content: str
    timestamp: datetime
    kind: Literal["message", "activity"] = "message"
    pending: bool = False


class ClaudeHistoryView(BaseModel):
    session_id: str
    collected_at: datetime
    source_updated_at: datetime
    truncated: bool
    messages: list[ClaudeHistoryMessageView]


class OpencodeHistoryBlockView(BaseModel):
    id: str
    kind: Literal["user", "agent", "activity"]
    content: str
    timestamp: datetime


class OpencodeHistoryView(BaseModel):
    session_id: str
    opencode_session_id: str
    title: str | None = None
    directory: str
    collected_at: datetime
    blocks: list[OpencodeHistoryBlockView]


class PaneView(BaseModel):
    id: str
    window_index: int
    pane_index: int
    active: bool
    command: str
    title: str
    width: int
    height: int


class PaneList(BaseModel):
    panes: list[PaneView]


class OutputView(BaseModel):
    session_id: str
    content: str
    captured_at: datetime


class TextInput(BaseModel):
    text: str = Field(max_length=65536)
    attachment_ids: list[str] = Field(default_factory=list, max_length=5)
    pane_id: str | None = Field(default=None, pattern=r"^\d{1,10}$")


class PaneTargetInput(BaseModel):
    pane_id: str | None = Field(default=None, pattern=r"^\d{1,10}$")


class AttachmentView(BaseModel):
    id: str
    name: str
    media_type: str
    size: int
    path: str


class ArtifactView(BaseModel):
    name: str
    media_type: str
    size: int
    modified_at: datetime


class ArtifactDirectoryView(BaseModel):
    path: str


class DirectoryEntryView(BaseModel):
    name: str
    type: Literal["file", "dir", "other"]
    size: int | None = None
    created_at: datetime | None = None
    modified_at: datetime | None = None


class DirectoryView(BaseModel):
    session_id: str
    path: str
    root: str
    parent: str | None = None
    entries: list[DirectoryEntryView]
    truncated: bool = False


class FileView(BaseModel):
    session_id: str
    path: str
    size: int
    content: str
    truncated: bool = False
    editable: bool = False


class MarkdownView(BaseModel):
    path: str
    content: str
    revision: str


class MarkdownInput(BaseModel):
    path: str = Field(min_length=1, max_length=4096)
    content: str = Field(max_length=256 * 1024)
    revision: str = Field(pattern=r"^[a-f0-9]{64}$")


class FileMetadataView(BaseModel):
    session_id: str
    path: str
    size: int
    modified_at: datetime
    media_type: str


class UploadResultView(BaseModel):
    session_id: str
    path: str
    name: str
    size: int


class KeyInput(BaseModel):
    key: str
    confirmed: bool = False
    pane_id: str | None = Field(default=None, pattern=r"^\d{1,10}$")


class ScrollInput(BaseModel):
    direction: Literal["up", "down"]
    ticks: int = Field(ge=1, le=50)
    pane_id: str | None = Field(default=None, pattern=r"^\d{1,10}$")


class ResizePaneInput(BaseModel):
    columns: int = Field(ge=20, le=500)
    rows: int = Field(ge=5, le=300)


class TerminateOrphanInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    control_id: str = Field(pattern=r"^[0-9a-f]{64}$")
    confirmed: bool = Field(default=False, strict=True)


class ConfirmedAction(BaseModel):
    confirmed: bool = False


class RenameSessionInput(BaseModel):
    name: str = Field(pattern=r"^[\p{L}\p{N}_-]+(?: [\p{L}\p{N}_-]+)*$", max_length=64)

    @field_validator("name", mode="before")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        return normalize("NFC", value)


class SnapshotSelectionInput(BaseModel):
    session_id: str = Field(pattern=r"^\d{1,10}$")
    mode: Literal[
        "shell",
        "codex",
        "claude",
        "antigravity",
        "antigravity_yolo",
        "opencode",
        "opencode_yolo",
        "manual",
    ]


class CreateSnapshotInput(BaseModel):
    name: str = Field(min_length=1, max_length=80)
    sessions: list[SnapshotSelectionInput] = Field(min_length=1, max_length=100)

    @model_validator(mode="after")
    def unique_sessions(self) -> "CreateSnapshotInput":
        ids = [session.session_id for session in self.sessions]
        if len(ids) != len(set(ids)):
            raise ValueError("Duplicate session ids")
        return self


class SnapshotSessionView(BaseModel):
    name: str
    directory: str
    mode: Literal[
        "shell",
        "codex",
        "claude",
        "antigravity",
        "antigravity_yolo",
        "opencode",
        "opencode_yolo",
        "manual",
    ]
    observed_command: str


class SnapshotView(BaseModel):
    id: str
    name: str
    created_at: datetime
    sessions: list[SnapshotSessionView]


class SnapshotList(BaseModel):
    snapshots: list[SnapshotView]


class BackupView(BaseModel):
    id: str
    created_at: datetime
    size: int
    sha256: str
    files: int


class BackupList(BaseModel):
    backups: list[BackupView]


class RestoreItemView(BaseModel):
    name: str
    status: Literal["restored", "skipped", "manual", "error"]
    detail: str


class RestoreResult(BaseModel):
    snapshot_id: str
    results: list[RestoreItemView]


class Accepted(BaseModel):
    accepted: bool = True


class RestoredSession(Accepted):
    session_id: str


class ArchivedSessionView(BaseModel):
    id: str
    name: str
    directory: str
    profile: Literal[
        "shell",
        "codex",
        "claude",
        "antigravity",
        "antigravity_yolo",
        "opencode",
        "opencode_yolo",
    ]
    agent_session_name: str | None = None
    summary: str | None = None
    # UUID della conversazione dell'agente (claude/codex) catturato
    # all'archiviazione; permette il resume diretto. `None` se ignoto.
    provider_session_id: str | None = None
    archived_by: str
    archived_at: datetime


class ArchiveList(BaseModel):
    archives: list[ArchivedSessionView]


def _optional_archive_text(
    value: str | None, *, max_length: int, multiline: bool
) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise TypeError("Invalid archive metadata")
    normalized = normalize("NFC", value).strip()
    if not normalized:
        return None
    allowed_controls = {"\n", "\t"} if multiline else set()
    if len(normalized) > max_length or any(
        (ord(character) < 32 and character not in allowed_controls) or ord(character) == 127
        for character in normalized
    ):
        raise ValueError("Invalid archive metadata")
    return normalized


class ArchiveSessionInput(BaseModel):
    confirmed: bool = False
    agent_session_name: str | None = Field(default=None, max_length=128)
    summary: str | None = Field(default=None, max_length=2000)

    @field_validator("agent_session_name", mode="before")
    @classmethod
    def normalize_agent_session_name(cls, value: str | None) -> str | None:
        return _optional_archive_text(value, max_length=128, multiline=False)

    @field_validator("summary", mode="before")
    @classmethod
    def normalize_summary(cls, value: str | None) -> str | None:
        return _optional_archive_text(value, max_length=2000, multiline=True)


class ArchiveDraftView(BaseModel):
    summary: str | None = None


class AuditEventView(BaseModel):
    id: int
    actor: str
    action: str
    target: str
    outcome: int
    created_at: datetime


class AuditList(BaseModel):
    events: list[AuditEventView]


class LoginInput(BaseModel):
    username: str = Field(default="admin", pattern=r"^[A-Za-z0-9_-]{1,64}$")
    password: str = Field(min_length=1, max_length=1024)


class LoginResult(BaseModel):
    csrf_token: str
    username: str = "legacy"
    role: Literal["admin", "operator", "viewer"] = "admin"


class UserView(BaseModel):
    username: str
    role: Literal["admin", "operator", "viewer"]
    active: bool
    created_at: datetime


class UserList(BaseModel):
    users: list[UserView]


class CreateUserInput(BaseModel):
    username: str = Field(pattern=r"^[A-Za-z0-9_-]{1,64}$")
    password: str = Field(min_length=16, max_length=1024)
    role: Literal["admin", "operator", "viewer"]


class UserStatusInput(BaseModel):
    active: bool


class CreateSessionInput(BaseModel):
    name: str = Field(pattern=r"^[\p{L}\p{N}_-]+(?: [\p{L}\p{N}_-]+)*$", max_length=64)
    directory: str = Field(min_length=1, max_length=4096)
    profile: Literal[
        "shell",
        "codex",
        "claude",
        "antigravity",
        "antigravity_yolo",
        "opencode",
        "opencode_yolo",
    ] = "shell"

    @field_validator("name", mode="before")
    @classmethod
    def normalize_name(cls, value: str) -> str:
        return normalize("NFC", value)


class PushPublicKeyView(BaseModel):
    public_key: str


class PushSubscriptionKeys(BaseModel):
    p256dh: str = Field(min_length=1, max_length=255)
    auth: str = Field(min_length=1, max_length=255)


# Un vero browser PushManager.subscribe() produce endpoint solo su questi
# host: un allowlist chiude l'SSRF (il poller Web Push chiama pywebpush con
# questo valore dalla rete del backend) senza rifiutare alcun uso legittimo.
PUSH_ENDPOINT_ALLOWED_HOSTS = {
    "fcm.googleapis.com",
    "updates.push.services.mozilla.com",
    "web.push.apple.com",
}
PUSH_ENDPOINT_ALLOWED_SUFFIXES = (".notify.windows.com",)


def _validate_push_endpoint_host(value: str) -> str:
    parsed = urlparse(value)
    if parsed.scheme != "https":
        raise ValueError("endpoint must use https")
    host = parsed.hostname
    if host is None or (
        host not in PUSH_ENDPOINT_ALLOWED_HOSTS
        and not host.endswith(PUSH_ENDPOINT_ALLOWED_SUFFIXES)
    ):
        raise ValueError("endpoint host is not a recognized push service")
    return value


class PushSubscriptionInput(BaseModel):
    endpoint: str = Field(min_length=1, max_length=2048)
    keys: PushSubscriptionKeys

    @field_validator("endpoint")
    @classmethod
    def endpoint_must_be_known_push_service(cls, value: str) -> str:
        return _validate_push_endpoint_host(value)


class PushUnsubscribeInput(BaseModel):
    endpoint: str = Field(min_length=1, max_length=2048)


class FavoriteView(BaseModel):
    id: str
    path: str
    label: str | None
    kind: str = "file"
    added_by: str
    added_at: datetime


class FavoriteList(BaseModel):
    favorites: list[FavoriteView]


class FavoriteInput(BaseModel):
    path: str = Field(min_length=1, max_length=4096)
    label: str | None = Field(default=None, max_length=255)
    kind: str = Field(default="file", pattern="^(file|dir)$")


class RecoverableSessionView(BaseModel):
    id: str
    session_id: str
    name: str
    directory: str
    profile: str
    provider_session_id: str | None
    last_seen_at: datetime
    alive: bool


class RecoveryList(BaseModel):
    sessions: list[RecoverableSessionView]
