import os
import secrets
import logging
from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from pathlib import Path

log = logging.getLogger(__name__)

# Secrets that may also be supplied as a file (Docker/Kubernetes secrets):
# TOME_<NAME>_FILE=/run/secrets/... is read in place of TOME_<NAME>. Each has
# a <name>_file field below, so the _FILE variable is resolved from the
# environment and .env like every other TOME_* variable.
FILE_SECRETS = (
    "secret_key",
    "hardcover_token",
    "google_books_key",
    "smtp_user",
    "smtp_password",
    "oidc_client_secret",
)


class Settings(BaseSettings):
    # TOME_ENV_FILE names another file to read instead of ./.env; the tests
    # point it at a file that does not exist so a developer's .env is ignored.
    model_config = SettingsConfigDict(
        env_prefix="TOME_", env_file=os.environ.get("TOME_ENV_FILE", ".env"), extra="ignore",
    )

    secret_key: str | None = None
    data_dir: Path = Path("./data")
    # library_dir: Tome owns this, files are organized here
    library_dir: Path = Path("./library")
    # incoming_dir: the Bindery — files here await triage before entering the library
    incoming_dir: Path = Path("./bindery")
    # calibre_dir: where the admin Calibre check looks first (env
    # TOME_CALIBRE_DIR). Only ever read; another folder can be typed in.
    calibre_dir: Path = Path("/calibre")
    port: int = 8080
    # Level for Tome's own log lines (env TOME_LOG_LEVEL): DEBUG, INFO,
    # WARNING or ERROR. Libraries stay at WARNING whatever this says.
    log_level: str = "INFO"
    hardcover_token: str | None = None
    # Canonical public origin (env TOME_PUBLIC_URL), e.g. "https://tome.example.org".
    # When set, it is baked verbatim into the KOReader plugin's SERVER_URL — the
    # authoritative way to pin the scheme/host behind a reverse proxy. When unset,
    # the plugin URL is inferred from the request (honouring X-Forwarded-Proto), so
    # plain HTTP / LAN / localhost deployments need not set it.
    public_url: str | None = None
    # Optional Google Books API key (env TOME_GOOGLE_BOOKS_KEY). When set, Google
    # Books requests are charged against your own Cloud project quota instead of
    # the shared anonymous pool — fixes 429/quota failures, which hit hardest for
    # non-English (e.g. zh-TW) catalogues that lean on Google as the fallback.
    google_books_key: str | None = None

    # SMTP (send-to-device)
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_user: str | None = None
    smtp_password: str | None = None
    smtp_from: str | None = None
    smtp_use_tls: bool = True
    smtp_use_ssl: bool = False
    smtp_daily_limit: int = 50

    # Outbound notifications (env TOME_OUTBOUND_NOTIFY): fan in-app
    # notifications out to each user's configured ntfy/Gotify/webhook
    # channels. Off = the kill-switch; per-user channels also toggle.
    outbound_notify: bool = True
    # Hosts a non-admin's notification channel may reach although they are not
    # public internet addresses (env TOME_WEBHOOK_ALLOWED_HOSTS, comma-separated
    # host names or IPs, e.g. "ntfy.lan,192.168.1.20"). Admins' channels may
    # point anywhere; everyone else's must resolve to public addresses.
    webhook_allowed_hosts: str = ""

    # Update check (env TOME_UPDATE_CHECK): once a day Tome asks update_check_url
    # for the latest release, sending only the version number, so admins see
    # "new version available" in Settings. Set false to never call out
    # (air-gapped installs).
    update_check: bool = True
    # Where the update check asks (env TOME_UPDATE_CHECK_URL). Forks and test
    # instances point this elsewhere.
    update_check_url: str = "https://upgrades.bndct.dev/latest.json"
    # Which web UI the server serves (env TOME_UI): "new" is the refreshed
    # interface; "classic" serves the frozen pre-3.0 look built from the last
    # 2.x release (frontend/dist-classic in the Docker image). The AI features
    # have no surface in classic; it is a visual hatch, not a second product.
    ui: str = "new"
    # Content-Security-Policy on the web UI's pages (env
    # TOME_CONTENT_SECURITY_POLICY). On by default: it stops script inside a
    # book from running in the reader. "off" drops the header.
    content_security_policy: str = "on"
    # Largest request body the API accepts, in MB (env TOME_MAX_UPLOAD_MB);
    # bigger book uploads get 413. 0 = no limit. A backup restore is exempt.
    max_upload_mb: int = 4096

    # Opt-in telemetry (env TOME_TELEMETRY): false pins the monthly report off
    # and hides the question entirely. True only means the admin may be asked;
    # nothing is sent without a stored, positive answer.
    telemetry: bool = True
    # Where the monthly report goes (env TOME_TELEMETRY_URL). Forks and test
    # instances point this elsewhere; the receiver is github.com/bndct-devops/tome-pulse.
    telemetry_url: str = "https://pulse.bndct.dev/v1/report"

    # Yearbook all year (env TOME_YEARBOOK_ALWAYS). Off by default: Yearbook is
    # seasonal (1 December to 31 January plus the introduction window, see
    # backend/services/yearbook_offer.py). True keeps the story, keep private
    # and making share links open on every day; the Home card and the bell
    # notice still follow their December/January/introduction rule.
    yearbook_always: bool = False

    # Auto-import settings
    auto_import: bool = False
    auto_import_interval: int = 300  # seconds

    # Library scan: worker processes for the CPU-bound extract/hash phase.
    # Default 1 = serial, in-process. This is deliberately the lean default:
    # serial already out-ingests every peer while keeping the lowest RAM, which
    # suits the modest hardware Tome usually runs on. Set TOME_SCAN_WORKERS>1
    # (e.g. = CPU cores) to fan extraction out across processes for big imports
    # on boxes with RAM to spare — each worker adds roughly 60-80 MB. DB writes
    # stay single-process regardless (SQLite is single-writer).
    scan_workers: int = 1

    # Wishlist feature
    wishlist_enabled: bool = True   # env TOME_WISHLIST_ENABLED — kill switch, defaults on
    wishlist_max_open_per_user: int = 100  # env TOME_WISHLIST_MAX — soft cap per user

    # Release detection (follow a series → "vol N is out" alerts). Off by
    # default: it polls Hardcover on a schedule and needs TOME_HARDCOVER_TOKEN.
    release_detection: bool = False        # env TOME_RELEASE_DETECTION
    release_check_interval: int = 86400    # env TOME_RELEASE_CHECK_INTERVAL, seconds

    # Hardcover sync (one-way Tome → Hardcover, ratings + reading progress).
    # Kill switch only: the feature is inert until a user links their PERSONAL
    # Hardcover API token in Settings (TOME_HARDCOVER_TOKEN above stays
    # metadata-fetch-only and is never used for sync).
    hardcover_sync_enabled: bool = True    # env TOME_HARDCOVER_SYNC_ENABLED
    hardcover_sync_interval: int = 1800    # env TOME_HARDCOVER_SYNC_INTERVAL, seconds between reconcile cycles

    # Send-to-KOReader inbox (env TOME_SEND_TO_KOREADER). On by default since
    # v1.7.0 ("Signature") after real-hardware validation; the web UI queues a
    # book to be pulled onto KOReader by the TomeSync plugin's inbox (no
    # email/Amazon). Set to false to disable — the flag remains the kill switch.
    send_to_koreader: bool = True
    # Show the native-app UI in Settings (Connect a phone QR, Connected devices).
    # On since the iPhone app entered public beta; set false to hide it again.
    # The pairing and device endpoints work either way.
    native_app: bool = True                # env TOME_NATIVE_APP

    # KOSync → plugin position bridge (env TOME_KOSYNC_POSITION_BRIDGE).
    # Experimental, off by default. The KOSync endpoint is deliberately a
    # one-way bridge (issue #156): third-party pushes never write
    # TomeSyncPosition. With this flag on, the PLUGIN's position pull
    # additionally considers the newest KOSync push for the same book —
    # read-side only, TomeSyncPosition is still never written from KOSync
    # data — so a device running the Tome plugin picks up progress made on a
    # third-party KOSync client (Crosspoint, Readest, stock KOReader sync).
    # See issue #175.
    kosync_position_bridge: bool = False

    # JWT settings
    jwt_algorithm: str = "HS256"
    # Only tokens without a device row (admin impersonation) expire; every
    # login is a revocable device login without expiry (see ClientDevice).
    # An impersonation token cannot be revoked, so it lives one hour.
    jwt_expire_minutes: int = 60
    # A browser sign-in unused this many days is signed out (and dropped from
    # Connected devices). 0 = never. The Tome app is not affected.
    web_session_idle_days: int = 90          # env TOME_WEB_SESSION_IDLE_DAYS

    # ── OIDC / SSO (env TOME_OIDC_*) ──────────────────────────────────────────
    # Additive single sign-on. Local username/password login stays unless
    # oidc_only is set. The callback mints the SAME Tome JWT, so all downstream
    # auth is unchanged.
    oidc_enabled: bool = False              # kill switch (default off)
    oidc_issuer: str | None = None         # e.g. https://auth.example.com (Authlib appends /.well-known/openid-configuration)
    oidc_client_id: str | None = None
    oidc_client_secret: str | None = None
    # Explicit public callback URL override. Highest priority; otherwise derived
    # from TOME_PUBLIC_URL, else the request origin (honouring X-Forwarded-Proto).
    # See backend/core/urls.py — must be the exact URL registered at the IdP.
    oidc_redirect_url: str | None = None
    oidc_scopes: str = "openid profile email groups"
    oidc_button_label: str = "Sign in with SSO"
    oidc_auto_create: bool = True          # provision unknown IdP users on first login
    oidc_groups_claim: str = "groups"      # claim carrying the user's group memberships
    oidc_admin_group: str | None = None    # group → Tome "admin"
    oidc_member_group: str | None = None   # group → Tome "member"
    oidc_guest_group: str | None = None    # group → Tome "guest"
    oidc_default_role: str = "guest"       # role when no group matches
    oidc_role_sync: str = "login"          # "login" (IdP is truth each login) | "create" (set once)
    oidc_allowed_group: str | None = None  # if set, membership required to log in at all
    oidc_post_login_redirect: str = "/auth/callback"  # frontend route that receives #token
    # Both need a working SSO configuration and are ignored without one (see
    # oidc_only_active / oidc_auto_connect_active), so a typo in the SSO
    # settings can never leave a server with no way to sign in.
    oidc_only: bool = False                # no account password is accepted anywhere (issue #357)
    oidc_auto_connect: bool = False        # the sign-in page goes straight to the IdP

    # Files to read the FILE_SECRETS from (env TOME_<NAME>_FILE). Paths, not
    # secrets: the contents land in the plain field, see _read_file_secrets.
    secret_key_file: Path | None = None
    hardcover_token_file: Path | None = None
    google_books_key_file: Path | None = None
    smtp_user_file: Path | None = None
    smtp_password_file: Path | None = None
    oidc_client_secret_file: Path | None = None

    @field_validator("log_level", mode="before")
    @classmethod
    def _known_log_level(cls, v):
        name = str(v or "").strip().upper()
        return name if name in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL") else "INFO"

    @field_validator(*(f"{name}_file" for name in FILE_SECRETS), mode="before")
    @classmethod
    def _empty_file_var_is_unset(cls, value):
        # TOME_<NAME>_FILE= would otherwise become Path("."), the current dir.
        return None if value == "" else value

    @model_validator(mode="after")
    def _read_file_secrets(self):
        """Fill each FILE_SECRETS field from TOME_<NAME>_FILE when set.

        Setting both TOME_<NAME> and TOME_<NAME>_FILE is an error rather than
        a guess.
        """
        for name in FILE_SECRETS:
            path = getattr(self, f"{name}_file")
            if path is None:
                continue
            var = f"TOME_{name.upper()}_FILE"
            if getattr(self, name):
                raise RuntimeError(
                    f"Both TOME_{name.upper()} and {var} are set. "
                    f"Set only one of them."
                )
            try:
                setattr(self, name, path.read_text().rstrip("\r\n"))
            except OSError as exc:
                raise RuntimeError(f"Cannot read {var}={path}: {exc}") from exc
        return self

    @property
    def oidc_configured(self) -> bool:
        """True only when SSO is enabled AND fully configured."""
        return bool(
            self.oidc_enabled
            and self.oidc_issuer
            and self.oidc_client_id
            and self.oidc_client_secret
        )

    @property
    def oidc_only_active(self) -> bool:
        """SSO is the only way to sign in: account passwords are refused."""
        return bool(self.oidc_only and self.oidc_configured)

    @property
    def oidc_auto_connect_active(self) -> bool:
        """The sign-in page sends a signed-out visitor straight to the IdP."""
        return bool(self.oidc_auto_connect and self.oidc_configured)

    @property
    def smtp_configured(self) -> bool:
        """True when a host is set, a sender exists, and auth is all-or-nothing.

        User and password must be both set or both empty: a half-set pair
        stays "not configured" so a typo in one variable keeps the clear setup
        message instead of surfacing as a server auth error.
        """
        if not self.smtp_host:
            return False
        if not (self.smtp_from or self.smtp_user):
            return False
        return bool(self.smtp_user) == bool(self.smtp_password)

    @property
    def smtp_from_address(self) -> str:
        return self.smtp_from or self.smtp_user or ""

    @property
    def db_path(self) -> Path:
        return self.data_dir / "tome.db"

    @property
    def covers_dir(self) -> Path:
        return self.data_dir / "covers"

    @property
    def cover_thumbs_dir(self) -> Path:
        return self.data_dir / "cover_thumbs"

    @property
    def generated_key_path(self) -> Path:
        return self.data_dir / "secret.key"

    def resolve_secret_key(self) -> str:
        """Return the JWT signing key. Called at startup after ensure_dirs().

        Precedence:
          1. TOME_SECRET_KEY env var (if set and non-empty).
          2. Contents of the file named by TOME_SECRET_KEY_FILE (read into
             secret_key at construction, see _read_file_secrets; setting
             both 1 and 2 is an error).
          3. Contents of {data_dir}/secret.key (Tome's own generated key).
          4. Generate a new 64-byte key, persist to {data_dir}/secret.key (mode 0600).
        """
        if self.secret_key and self.secret_key.strip():
            if self.secret_key.strip() == "change-me-in-production":
                raise RuntimeError(
                    "TOME_SECRET_KEY (or TOME_SECRET_KEY_FILE) is set to the historical default literal "
                    "'change-me-in-production'. Unset it (to auto-generate) or "
                    "set it to a real random value."
                )
            return self.secret_key.strip()

        key_file = self.generated_key_path
        if key_file.exists():
            try:
                return key_file.read_text().strip()
            except PermissionError as exc:
                raise RuntimeError(
                    f"Cannot read {key_file}: it was created by a different user "
                    f"(the file is mode 0600). Tome is running as uid={os.getuid()} "
                    f"gid={os.getgid()}. Either run the container with PUID/PGID "
                    f"matching the owner of your /data directory, chown /data on "
                    f"the host to the uid Tome runs as, or set TOME_SECRET_KEY "
                    f"explicitly."
                ) from exc

        new_key = secrets.token_urlsafe(64)
        try:
            key_file.write_text(new_key)
        except PermissionError as exc:
            raise RuntimeError(
                f"Cannot write {key_file}: /data is not writable by uid={os.getuid()} "
                f"gid={os.getgid()}. Run the container with PUID/PGID matching the "
                f"owner of your /data directory, or chown it on the host."
            ) from exc
        try:
            key_file.chmod(0o600)
        except OSError:
            pass
        log.warning(
            "TOME_SECRET_KEY not set. Generated a new key at %s. "
            "All pre-existing JWTs are now invalid; users must log in again.",
            key_file,
        )
        return new_key

    def ensure_dirs(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.covers_dir.mkdir(parents=True, exist_ok=True)
        self.library_dir.mkdir(parents=True, exist_ok=True)
        self.incoming_dir.mkdir(parents=True, exist_ok=True)


settings = Settings()
