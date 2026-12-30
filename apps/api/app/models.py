from __future__ import annotations

import uuid
from datetime import date, datetime, timezone

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    DDL,
    event,
    BigInteger,
    Boolean,
    Computed,
    Date,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.config import get_settings
from app.db import Base

DIMS = get_settings().embedding_dims


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _uuid() -> uuid.UUID:
    return uuid.uuid4()


class User(Base):
    __tablename__ = "users"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    email: Mapped[str] = mapped_column(String(320))
    display_name: Mapped[str] = mapped_column(String(200), default="")
    primary_provider: Mapped[str] = mapped_column(String(20))
    timezone: Mapped[str] = mapped_column(String(64), default="Asia/Kolkata")
    coder_seeded: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    # Set by an admin (docs/ADMIN.md): a suspended user can't sign in, chat or run tasks until it is cleared.
    suspended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Made an admin in the console (app/auth/access.py); ADMIN_EMAILS is the other way in.
    admin_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Meeting settings (app/meetings/autojoin.py): bot_auto_join, its consent time, and calendar meetings skipped.
    meeting_prefs: Mapped[dict] = mapped_column(JSONB, default=dict)
    # Look of the app (app/account/appearance.py): text size, corners, borders, theme colours, fonts, background.
    appearance: Mapped[dict] = mapped_column(JSONB, default=dict)
    # How the agent uses this user's own computer (app/desktop/prefs.py): the desktop sandbox, and whether website
    # chats run on the computer while its desktop app is online.
    computer_prefs: Mapped[dict] = mapped_column(JSONB, default=dict)
    assistant_prefs: Mapped[dict] = mapped_column(JSONB, default=dict)
    # Memory was wiped at this moment: agents no longer look things up in chats from before it.
    memory_reset_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # The privacy notice this person accepted, 0 for none, and when they withdrew (docs/PRIVACY.md).
    consent_version: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    consent_withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    @property
    def stopped(self) -> bool:
        """No work may be done on this person's data: suspended by an admin, or they withdrew their consent."""
        return self.suspended_at is not None or self.consent_withdrawn_at is not None


class BrowserProfile(Base):
    """One user's cloud-browser cookies, encrypted, so a recycled computer starts as a returning visitor.
    Per user only; never shared or copied between users (docs/BROWSING.md)."""

    __tablename__ = "browser_profiles"
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    state_enc: Mapped[str] = mapped_column(Text, default="")
    cookie_count: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class AgentBrowserProfile(Base):
    """Cookies of one agent's own browser on the cloud computer, encrypted (docs/AGENT_BROWSERS.md). ``space`` is the
    profile they came from; cookies saved for an older space (before "Sign out of everything") are never restored."""

    __tablename__ = "agent_browser_profiles"
    agent_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspace_agents.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    space: Mapped[str] = mapped_column(String(80), default="")
    state_enc: Mapped[str] = mapped_column(Text, default="")
    cookie_count: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class BrowserRun(Base):
    """One browser_task run as the user can watch it afterwards (docs/BROWSING.md "Run history"): each step's action,
    the planner's one-line reason, whether it worked, the page, and a small screenshot in storage."""

    __tablename__ = "browser_runs"
    __table_args__ = (Index("ix_browser_runs_user_started", "user_id", "started_at"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    trace_id: Mapped[str] = mapped_column(String(64), default="")
    goal: Mapped[str] = mapped_column(Text, default="")
    host: Mapped[str] = mapped_column(String(255), default="")
    status: Mapped[str] = mapped_column(String(20), default="running")  # running | completed | replayed | recovered | stopped | needs_you
    result: Mapped[str] = mapped_column(Text, default="")
    steps: Mapped[list] = mapped_column(JSONB, default=list)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)


class SiteLogin(Base):
    """A website sign-in the user saved for the browser (docs/BROWSING.md "Saved sign-ins"). The user enters it in the
    app, never in chat; both values are encrypted with the app key. Code types them into the page as
    {{login_username}} / {{login_password}}: the model only ever sees those names."""

    __tablename__ = "site_logins"
    __table_args__ = (UniqueConstraint("user_id", "host"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    host: Mapped[str] = mapped_column(String(255))
    label: Mapped[str] = mapped_column(String(200), default="")
    username_enc: Mapped[str] = mapped_column(Text, default="")
    password_enc: Mapped[str] = mapped_column(Text, default="")
    # The agents allowed to use this sign-in, as id strings (app/browser_runs/logins.py "Access"). None until it is
    # first worked out from the agents' skills; [] means no agent may use it.
    agent_ids: Mapped[list | None] = mapped_column(JSONB, nullable=True, default=None)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class BrowserTrace(Base):
    """A browser flow that worked before (a finished browser_task, or a teach-mode DOM recording), stored as
    selector steps so it can be replayed without a model call per step (docs/BROWSING.md "Fast browser").
    Secret values are never stored: a password/OTP step keeps only its parameter name."""

    __tablename__ = "browser_traces"
    __table_args__ = (Index("ix_browser_traces_user_host", "user_id", "host"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    host: Mapped[str] = mapped_column(String(255), default="")
    name: Mapped[str] = mapped_column(String(200), default="")
    goal: Mapped[str] = mapped_column(Text, default="")
    start_url: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[str] = mapped_column(String(20), default="task")  # task | teach
    skill_id: Mapped[str] = mapped_column(String(64), default="")
    steps: Mapped[list] = mapped_column(JSONB, default=list)
    params: Mapped[list] = mapped_column(JSONB, default=list)
    uses: Mapped[int] = mapped_column(Integer, default=0)
    successes: Mapped[int] = mapped_column(Integer, default=0)
    failures: Mapped[int] = mapped_column(Integer, default=0)
    # A fix the recovery step found when the site changed (docs/BROWSING.md "Healing saved runs"). Replays keep
    # using ``steps`` until the user accepts it; ``prior_steps`` keeps the replaced version for one undo.
    proposed_steps: Mapped[list | None] = mapped_column(JSONB, nullable=True, default=None)
    proposed_note: Mapped[list | None] = mapped_column(JSONB, nullable=True, default=None)
    proposed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)
    prior_steps: Mapped[list | None] = mapped_column(JSONB, nullable=True, default=None)
    run_key_hash: Mapped[str] = mapped_column(String(64), default="")  # sha256 of the key outside systems start it with
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class Account(Base):
    """An OAuth identity (Google or Microsoft). Used for sign-in and for the built-in mail connector."""

    __tablename__ = "accounts"
    __table_args__ = (UniqueConstraint("provider", "subject"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    provider: Mapped[str] = mapped_column(String(20))
    subject: Mapped[str] = mapped_column(String(255))
    email: Mapped[str] = mapped_column(String(320))
    refresh_token_enc: Mapped[str | None] = mapped_column(Text)
    scopes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


def working(user_id):
    """SQL: the person a row belongs to isn't ``User.stopped``. For the loops that pick up work nobody asked for just now."""
    from sqlalchemy import exists

    return exists().where(User.id == user_id, User.suspended_at.is_(None), User.consent_withdrawn_at.is_(None))


class AuthSession(Base):
    __tablename__ = "auth_sessions"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked: Mapped[bool] = mapped_column(Boolean, default=False)
    user_agent: Mapped[str] = mapped_column(String(300), default="")
    # Waits for a two-step code: counts as signed out until then (app/auth/two_step.py).
    needs_code: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")


class TwoStepLogin(Base):
    """Two-step sign-in with an authenticator app (app/auth/two_step.py). On once ``confirmed_at`` is set."""

    __tablename__ = "two_step_logins"
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    secret_enc: Mapped[str] = mapped_column(Text, default="")
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_counter: Mapped[int] = mapped_column(BigInteger, default=0)  # the last code used, so none works twice
    recovery_hash: Mapped[list] = mapped_column(JSONB, default=list)
    failed_count: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class PrivacySettings(Base):
    """One row: who the company is, its contact, and the draft texts (app/privacy/service.py DEFAULTS)."""

    __tablename__ = "privacy_settings"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    data: Mapped[dict] = mapped_column(JSONB, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class PrivacyNotice(Base):
    """A published privacy notice and terms. Never changed: a new text is a new version."""

    __tablename__ = "privacy_notices"
    version: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    privacy_text: Mapped[str] = mapped_column(Text)
    terms_text: Mapped[str] = mapped_column(Text)
    ask_again: Mapped[bool] = mapped_column(Boolean, default=True)
    published_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ConsentRecord(Base):
    """Proof of one consent or withdrawal. Rows are only added."""

    __tablename__ = "consent_records"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    action: Mapped[str] = mapped_column(String(20))  # accepted | withdrawn
    version: Mapped[int] = mapped_column(Integer)
    adult: Mapped[bool] = mapped_column(Boolean, default=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    ip: Mapped[str] = mapped_column(String(64), default="")
    user_agent: Mapped[str] = mapped_column(String(300), default="")


class PrivacyRequest(Base):
    """What a person asked about their data, or complained about, and the answer."""

    __tablename__ = "privacy_requests"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20))
    message: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="open")  # open | answered
    answer: Mapped[str] = mapped_column(Text, default="")
    reminded: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    due_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class RetainedEvent(Base):
    """The security log of a deleted account, without its name (app/privacy/service.py ``retain``)."""

    __tablename__ = "retained_events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    person_key: Mapped[str] = mapped_column(String(64), index=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    action: Mapped[str] = mapped_column(String(60))
    ip: Mapped[str] = mapped_column(String(64), default="")


class Incident(Base):
    """One entry in the breach register (app/privacy/incidents.py)."""

    __tablename__ = "incidents"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    title: Mapped[str] = mapped_column(String(200))
    found_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    happened: Mapped[str] = mapped_column(String(300), default="")
    what: Mapped[str] = mapped_column(Text, default="")
    cause: Mapped[str] = mapped_column(Text, default="")
    data_kinds: Mapped[str] = mapped_column(Text, default="")
    consequences: Mapped[str] = mapped_column(Text, default="")
    measures: Mapped[str] = mapped_column(Text, default="")
    prevention: Mapped[str] = mapped_column(Text, default="")
    advice: Mapped[str] = mapped_column(Text, default="")
    everyone: Mapped[bool] = mapped_column(Boolean, default=False)
    emails: Mapped[list] = mapped_column(JSONB, default=list)
    reminded: Mapped[list] = mapped_column(JSONB, default=list)
    created_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    board_told_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    board_reported_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    telling_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    people_told_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class IncidentNotice(Base):
    """That one person was told about one breach, and whether the email went out."""

    __tablename__ = "incident_notices"
    incident_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("incidents.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    ok: Mapped[bool] = mapped_column(Boolean, default=False)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Team(Base):
    """A group of Lumio users who share skills and one activity log (docs/TEAMS.md). Mail, calendars, connectors,
    agents and memory stay each person's own."""

    __tablename__ = "teams"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(120))
    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class TeamMember(Base):
    __tablename__ = "team_members"
    team_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True)
    role: Mapped[str] = mapped_column(String(12), default="member")  # owner | admin | member | viewer
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class TeamInvite(Base):
    """An emailed invitation. Only the hash of its token is kept; it works once, for that email, for 7 days."""

    __tablename__ = "team_invites"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    team_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"), index=True)
    email: Mapped[str] = mapped_column(String(320))
    role: Mapped[str] = mapped_column(String(12), default="member")
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    invited_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class TeamWorkflow(Base):
    """A workflow shared with a team as portable JSON (app/workflows/portable.py): no secrets, run history or the
    sharer's ids. Teammates add their own copy, which runs with their own agents and connectors."""

    __tablename__ = "team_workflows"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    team_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"), index=True)
    shared_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    source_workflow_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    mode: Mapped[str] = mapped_column(String(20), default="sequential")
    spec: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class TeamSkill(Base):
    """A copy of a member's skill shared with the team: its steps and instructions, never its screenshots, narration
    or anything typed that looked like a secret. Teammates add their own copy to use it."""

    __tablename__ = "team_skills"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    team_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"), index=True)
    shared_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    source_skill_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    name: Mapped[str] = mapped_column(String(160))
    kind: Mapped[str] = mapped_column(String(20), default="saved")
    description: Mapped[str] = mapped_column(Text, default="")
    instruction: Mapped[str] = mapped_column(Text, default="")
    steps: Mapped[list] = mapped_column(JSONB, default=list)
    flow: Mapped[dict] = mapped_column(JSONB, default=dict)
    files: Mapped[list] = mapped_column(JSONB, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
class Subscription(Base):
    """A user's paid plan (docs/BILLING.md), kept in step by Stripe's webhooks. No row means the free plan."""

    __tablename__ = "subscriptions"
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    plan: Mapped[str] = mapped_column(String(20), default="free")  # free | pro
    status: Mapped[str] = mapped_column(String(30), default="")  # Stripe's: active, trialing, past_due, canceled…
    stripe_customer_id: Mapped[str] = mapped_column(String(80), default="", index=True)
    stripe_subscription_id: Mapped[str] = mapped_column(String(80), default="")
    current_period_end: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_at_period_end: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class SignupInvite(Base):
    """An email or a whole domain allowed to create an account while SIGNUP_MODE is invite (docs/ADMIN.md)."""

    __tablename__ = "signup_invites"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    value: Mapped[str] = mapped_column(String(320), unique=True)  # "asha@x.com" or "acme.com", lowercase
    note: Mapped[str] = mapped_column(String(200), default="")
    invited_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class AuditEvent(Base):
    """Who did what, when (docs/ADMIN.md "Audit log"): sign-ins, approvals, admin actions, workspace changes.
    ``user_id`` is whose account it concerns; ``actor_id`` who did it (the same person, or an admin)."""

    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)
    user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    actor_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    action: Mapped[str] = mapped_column(String(60))
    target: Mapped[str] = mapped_column(String(300), default="")
    detail: Mapped[dict] = mapped_column(JSONB, default=dict)
    ip: Mapped[str] = mapped_column(String(64), default="")


class PasswordLogin(Base):
    """Email and password sign-in (docs/AUTH.md). The row exists from sign-up; ``user_id`` is set when the address is
    verified, and only a verified login can sign in. The password is stored as a salted scrypt hash."""

    __tablename__ = "password_logins"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)  # lowercased
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True, nullable=True)
    display_name: Mapped[str] = mapped_column(String(200), default="")
    password_hash: Mapped[str] = mapped_column(String(300))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    failed_count: Mapped[int] = mapped_column(Integer, default=0)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class Connector(Base):
    __tablename__ = "connectors"
    __table_args__ = (UniqueConstraint("user_id", "slug"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20))  # builtin | mcp
    provider: Mapped[str] = mapped_column(String(20))  # gmail | outlook | mcp
    account_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("accounts.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(120))
    slug: Mapped[str] = mapped_column(String(40))
    alias: Mapped[str | None] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    server_url: Mapped[str | None] = mapped_column(Text)
    transport: Mapped[str] = mapped_column(String(20), default="streamable_http")
    auth_type: Mapped[str] = mapped_column(String(20), default="provider")  # provider | oauth | bearer | header | none
    credentials_enc: Mapped[str | None] = mapped_column(Text)
    server_key: Mapped[str | None] = mapped_column(String(300), index=True)
    # The desktop app's token, hashed, so a call from the app finds its row directly (app/desktop/agent.py).
    agent_token_hash: Mapped[str | None] = mapped_column(String(64))
    tags: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    default_for: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    health: Mapped[str] = mapped_column(String(20), default="pending")  # pending | ok | auth_expired | down
    health_detail: Mapped[str] = mapped_column(Text, default="")
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ServerCard(Base):
    """Shared per tool-set (not per user): capability card, groups, core tools."""

    __tablename__ = "server_cards"
    server_key: Mapped[str] = mapped_column(String(300), primary_key=True)
    title: Mapped[str] = mapped_column(String(200))
    card: Mapped[str] = mapped_column(Text)
    tags: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    groups: Mapped[dict] = mapped_column(JSONB, default=dict)  # {group: {"label": str, "tools": [names]}}
    core_tools: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    tool_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ToolIndex(Base):
    """Shared tool registry row. Embeddings are computed once per tool-set and reused by every user."""

    __tablename__ = "tool_index"
    __table_args__ = (
        UniqueConstraint("server_key", "tool_name"),
        Index("ix_tool_index_tsv", "search_tsv", postgresql_using="gin"),
        Index(
            "ix_tool_index_embedding",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    server_key: Mapped[str] = mapped_column(String(300), index=True)
    tool_name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str] = mapped_column(Text)
    group: Mapped[str] = mapped_column(String(80))
    input_schema: Mapped[dict] = mapped_column(JSONB)
    read_only: Mapped[bool] = mapped_column(Boolean, default=True)
    destructive: Mapped[bool] = mapped_column(Boolean, default=False)
    # Which approval policy wrote read_only/destructive. 1: current (MCP read-only only when the server says so).
    # 2: an MCP row written under the old "safe unless named delete/send" default, reset to needs-approval at
    # startup and waiting for its connector to re-sync. See app/db.py _migrate_tool_policy.
    policy_v: Mapped[int] = mapped_column(Integer, default=1)
    requires: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    produces: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    tags: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    search_text: Mapped[str] = mapped_column(Text)
    search_tsv = mapped_column(TSVECTOR, Computed("to_tsvector('simple', search_text)", persisted=True))
    embedding = mapped_column(Vector(DIMS), nullable=True)


class ToolUsage(Base):
    __tablename__ = "tool_usage"
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    connector_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    tool_name: Mapped[str] = mapped_column(String(128), primary_key=True)
    success: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    failure: Mapped[int] = mapped_column(Integer, default=0, server_default="0")


class ToolEdge(Base):
    """Tools that tend to run in sequence (shared per tool-set)."""

    __tablename__ = "tool_edges"
    server_key: Mapped[str] = mapped_column(String(300), primary_key=True)
    from_tool: Mapped[str] = mapped_column(String(128), primary_key=True)
    to_tool: Mapped[str] = mapped_column(String(128), primary_key=True)
    count: Mapped[int] = mapped_column(Integer, default=0)


class WorkspaceAgent(Base):
    """A named bot the user can chat with. Groups of these can talk to each other."""

    __tablename__ = "workspace_agents"
    __table_args__ = (UniqueConstraint("user_id", "name"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    title: Mapped[str] = mapped_column(String(160), default="")
    instructions: Mapped[str] = mapped_column(Text, default="")
    # Focus picked on the agent's first screen: email_calendar | coding | research | errands | "" (see agents/focus.py)
    focus: Mapped[str] = mapped_column(String(40), default="")
    color: Mapped[str] = mapped_column(String(16), default="#f97316")
    avatar: Mapped[str] = mapped_column(Text, default="")
    kind: Mapped[str] = mapped_column(String(20), default="custom")  # default | custom
    pinned: Mapped[bool] = mapped_column(Boolean, default=False)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    unread: Mapped[bool] = mapped_column(Boolean, default=False)
    # Lessons the user accepted (app/quality/lessons.py): [{id, text, source, at}]. Added to the agent's prompt after
    # its own instructions, which stay exactly as the user wrote them.
    lessons: Mapped[list] = mapped_column(JSONB, default=list)
    # Who may hand this agent work (app/handoffs/service.py): {"mode": "anyone" | "selected" | "nobody", "agents": [ids]}.
    # Empty means anyone. The user can always message it.
    accepts_from: Mapped[dict] = mapped_column(JSONB, default=dict)
    # Budgets and limits (app/budgets/service.py): {"daily_usd": float, "monthly_usd": float, "task_minutes": int}. Empty = none.
    limits: Mapped[dict] = mapped_column(JSONB, default=dict)
    # Its own browser (app/agent_browsers/service.py): {"mode": "shared" | "own", "epoch": int}. Empty = shared.
    browser: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class AgentMessage(Base):
    """A receipt for one agent handing work to another (docs/HANDOFFS.md): sent -> received -> done | failed | cancelled,
    or refused when the receiver's rule doesn't allow the sender."""

    __tablename__ = "agent_messages"
    __table_args__ = (Index("ix_agent_messages_user_created", "user_id", "created_at"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    from_agent_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    to_agent_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    from_name: Mapped[str] = mapped_column(String(80), default="")
    to_name: Mapped[str] = mapped_column(String(80), default="")
    channel: Mapped[str] = mapped_column(String(20), default="delegate")  # delegate | teammate
    status: Mapped[str] = mapped_column(String(20), default="sent")
    task: Mapped[str] = mapped_column(Text, default="")
    reply: Mapped[str] = mapped_column(Text, default="")
    reason: Mapped[str] = mapped_column(String(400), default="")
    job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    parent_job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    session_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class GitHubInstallation(Base):
    """Legacy: a GitHub App installation from the removed GitHub App path. Kept as history; no longer read or written."""

    __tablename__ = "github_installations"
    __table_args__ = (UniqueConstraint("user_id", "installation_id"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    installation_id: Mapped[int] = mapped_column(BigInteger, index=True)
    account_login: Mapped[str] = mapped_column(String(100), default="")
    account_type: Mapped[str] = mapped_column(String(20), default="")  # User | Organization
    repository_selection: Mapped[str] = mapped_column(String(20), default="")  # all | selected
    permissions: Mapped[dict] = mapped_column(JSONB, default=dict)
    suspended: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class DeployCredential(Base):
    """A user's CLI credential for one deploy platform (Render, Vercel, Fly, …), Fernet-encrypted.

    Entered on the Connectors page only; the agent gets env names, never values (app/agent/deploy.py)."""

    __tablename__ = "deploy_credentials"
    __table_args__ = (UniqueConstraint("user_id", "platform"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    platform: Mapped[str] = mapped_column(String(20))
    credentials_enc: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class ModelKey(Base):
    """A user's own key for one model provider (app/model_keys, docs/LLD.md "Model gateway"), Fernet-encrypted.

    Entered on the Models page only and never sent back: the page sees the provider, label and last four characters."""

    __tablename__ = "model_keys"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    provider: Mapped[str] = mapped_column(String(30))  # openai | anthropic | google | xai | groq | openrouter | openai_compatible
    label: Mapped[str] = mapped_column(String(80), default="")
    key_enc: Mapped[str] = mapped_column(Text)
    hint: Mapped[str] = mapped_column(String(12), default="")  # last four characters, for the page
    base_url: Mapped[str] = mapped_column(String(300), default="")  # openai_compatible only
    status: Mapped[str] = mapped_column(String(20), default="unchecked")  # ok | failed | unchecked
    status_note: Mapped[str] = mapped_column(Text, default="")
    models: Mapped[list] = mapped_column(JSONB, default=list)  # model ids the key can use, from its last check
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class ModelChoice(Base):
    """Which saved key and model a user picked for one purpose: scope "user" is their default, an agent id (phase 3)
    is that agent's own choice. Removing the key removes the choice, so calls go back to Lumio's model."""

    __tablename__ = "model_choices"
    __table_args__ = (UniqueConstraint("user_id", "scope", "purpose"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    scope: Mapped[str] = mapped_column(String(64), default="user")
    purpose: Mapped[str] = mapped_column(String(20))  # agent | small
    # No key: Lumio's own model, chosen only to set its reasoning.
    key_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("model_keys.id", ondelete="CASCADE"), nullable=True)
    model: Mapped[str] = mapped_column(String(160))
    tier: Mapped[str] = mapped_column(String(20), default="")  # OpenAI service tier: "" | flex | priority | ultrafast
    reasoning: Mapped[str] = mapped_column(String(20), default="")  # "" (default) | none | low | medium | high
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class AgentConnector(Base):
    """When rows exist for a connector, only those agents may use it. No rows = every agent."""

    __tablename__ = "agent_connectors"
    __table_args__ = (UniqueConstraint("agent_id", "connector_id"),)
    agent_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspace_agents.id", ondelete="CASCADE"), primary_key=True)
    connector_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("connectors.id", ondelete="CASCADE"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class AgentToolkit(Base):
    """When rows exist for a Composio toolkit, only those agents may use it. No rows = every agent."""

    __tablename__ = "agent_toolkits"
    __table_args__ = (UniqueConstraint("agent_id", "toolkit"),)
    agent_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspace_agents.id", ondelete="CASCADE"), primary_key=True)
    toolkit: Mapped[str] = mapped_column(String(80), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class AgentGroup(Base):
    __tablename__ = "agent_groups"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    outcome: Mapped[str] = mapped_column(Text, default="")
    owner_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class AgentGroupMember(Base):
    __tablename__ = "agent_group_members"
    __table_args__ = (UniqueConstraint("group_id", "agent_id"),)
    group_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agent_groups.id", ondelete="CASCADE"), primary_key=True)
    agent_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspace_agents.id", ondelete="CASCADE"), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ChatSession(Base):
    __tablename__ = "chat_sessions"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(200), default="New chat")
    state: Mapped[dict] = mapped_column(JSONB, default=dict)  # working memory
    agent_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    group_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    # Which window lists it: "main" is the Chat page (also workflow runs and goals), "" is its agent's or group's own.
    channel: Mapped[str] = mapped_column(String(20), default="", server_default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class ChatMessage(Base):
    __tablename__ = "chat_messages"
    __table_args__ = (Index("ix_chat_messages_session", "session_id", "id"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    session_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("chat_sessions.id", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    role: Mapped[str] = mapped_column(String(20))
    content: Mapped[str] = mapped_column(Text)
    meta: Mapped[dict] = mapped_column(JSONB, default=dict)
    request_id: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ThreadSummary(Base):
    __tablename__ = "thread_summaries"
    connector_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    thread_id: Mapped[str] = mapped_column(String(300), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    last_message_id: Mapped[str] = mapped_column(String(300))
    summary: Mapped[dict] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class RouteLog(Base):
    __tablename__ = "route_logs"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    request_id: Mapped[str] = mapped_column(String(64), index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    session_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    path: Mapped[str] = mapped_column(String(30))
    candidates: Mapped[list] = mapped_column(JSONB, default=list)
    chosen: Mapped[dict] = mapped_column(JSONB, default=dict)
    outcome: Mapped[str] = mapped_column(String(30), default="")
    latency_ms: Mapped[float] = mapped_column(Float, default=0.0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class MemoryBlock(Base):
    """Per-agent core memory (voice, prefs, coding). One row per agent and label."""

    __tablename__ = "memory_blocks"
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    agent_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspace_agents.id", ondelete="CASCADE"), primary_key=True
    )
    label: Mapped[str] = mapped_column(String(50), primary_key=True)
    value: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class Commitment(Base):
    __tablename__ = "commitments"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    connector_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    text: Mapped[str] = mapped_column(Text)
    counterparty: Mapped[str] = mapped_column(String(320), default="")
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(String(20), default="open")
    message_id: Mapped[str] = mapped_column(String(300), default="")
    thread_id: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Goal(Base):
    """A long-term goal of the user (docs/GOALS.md): shared by all their agents, at most 12 active."""

    __tablename__ = "goals"
    plan: Mapped[dict] = mapped_column(JSONB, default=dict)
    __table_args__ = (UniqueConstraint("user_id", "short_id", name="uq_goals_user_short"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    short_id: Mapped[str] = mapped_column(String(12))
    text: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="active")  # active | proposed | done | retired
    source: Mapped[str] = mapped_column(String(10), default="user")  # user | agent | reflect
    note: Mapped[str] = mapped_column(Text, default="")  # why the agent proposed it, or what changed
    # How the assistant follows it (app/goals/coach.py): about, headline, rhythm, chat, links to routines and reminders.
    coach: Mapped[dict] = mapped_column(JSONB, default=dict)
    checkin_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), index=True)  # next time it writes first
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class ConversationGoal(Base):
    """The one goal of a conversation, with an optional token budget (docs/GOALS.md "Conversation goal")."""

    __tablename__ = "conversation_goals"
    session_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("chat_sessions.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    objective: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="active")  # active | paused | budget_limited | complete
    budget_tokens: Mapped[int] = mapped_column(BigInteger, default=0)  # 0 = no budget
    used_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    summary: Mapped[str] = mapped_column(Text, default="")  # what was done, when complete
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class BoardCard(Base):
    """A card on a conversation's shared task board (docs/GOALS.md "Task board"): the user and the agent edit it."""

    __tablename__ = "board_cards"
    __table_args__ = (
        UniqueConstraint("session_id", "short_id", name="uq_board_cards_session_short"),
        Index("ix_board_cards_session", "session_id", "position"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    session_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("chat_sessions.id", ondelete="CASCADE"))
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    short_id: Mapped[str] = mapped_column(String(12))  # c1, c2, ... per conversation
    title: Mapped[str] = mapped_column(String(300))
    # todo | in_progress | awaiting_approval | ready | blocked | done | rejected
    status: Mapped[str] = mapped_column(String(20), default="todo")
    plan: Mapped[str] = mapped_column(Text, default="")
    acceptance: Mapped[str] = mapped_column(Text, default="")
    assignee: Mapped[str] = mapped_column(String(100), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    evidence: Mapped[str] = mapped_column(Text, default="")
    position: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[str] = mapped_column(String(10), default="user")  # user | agent
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class LoopState(Base):
    """Per-user state of the background loop (docs/GOALS.md "Background loop"): the "seen up to" mark and a lease."""

    __tablename__ = "loop_states"
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    mark: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # moves only when a tick succeeds
    ticked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str] = mapped_column(Text, default="")
    ticks: Mapped[int] = mapped_column(Integer, default=0)
    settings: Mapped[dict] = mapped_column(JSONB, default=dict)  # briefing on/off, time, channel; last briefing date
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class LoopNote(Base):
    """What the background loop decided about a goal (note or escalate), and the daily briefing it wrote."""

    __tablename__ = "loop_notes"
    __table_args__ = (Index("ix_loop_notes_user_created", "user_id", "created_at"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(20))  # note | escalate | briefing | reflect
    goal_id: Mapped[str] = mapped_column(String(12), default="")
    text: Mapped[str] = mapped_column(Text, default="")
    data: Mapped[dict] = mapped_column(JSONB, default=dict)  # job id, briefing buckets, proposed changes
    status: Mapped[str] = mapped_column(String(20), default="new")  # new | seen | applied | dismissed
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Nudge(Base):
    """A reminder Lumio sends the user by itself (docs/NUDGES.md): a commitment or bill coming due, a meeting soon,
    a goal that needs a check-in, work waiting for the user, or a reminder they set. One row per thing to say, so
    ``(user_id, dedupe_key)`` makes every nudge happen once however many workers scan."""

    __tablename__ = "nudges"
    __table_args__ = (
        UniqueConstraint("user_id", "dedupe_key", name="uq_nudges_user_key"),
        Index("ix_nudges_due", "status", "notify_at"),
        Index("ix_nudges_push", "push_state", "push_at"),
        Index("ix_nudges_user_sent", "user_id", "sent_at"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    kind: Mapped[str] = mapped_column(String(20))  # commitment | bill | meeting | brief | goal | task | reminder
    dedupe_key: Mapped[str] = mapped_column(String(300))
    title: Mapped[str] = mapped_column(String(300))
    body: Mapped[str] = mapped_column(Text, default="")
    href: Mapped[str] = mapped_column(String(500), default="")  # where the user acts on it, an app path
    action: Mapped[str] = mapped_column(String(40), default="Open")  # the link's label
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # when the thing itself is due
    notify_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)  # when to tell the user
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # after this, telling is pointless
    status: Mapped[str] = mapped_column(String(12), default="pending")  # pending | sent | done | dismissed | expired
    seen: Mapped[bool] = mapped_column(Boolean, default=False)
    snoozes: Mapped[int] = mapped_column(Integer, default=0)
    # Notifications outside the app (desktop, the default channel): '' | due | held (quiet hours) | done | skipped
    push_state: Mapped[str] = mapped_column(String(10), default="")
    push_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pushed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered: Mapped[dict] = mapped_column(JSONB, default=dict)  # {"desktop": "sent", "channel": "sent", "skip": why}
    source: Mapped[dict] = mapped_column(JSONB, default=dict)  # {"commitment_id": 3} and the like
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class NudgeState(Base):
    """Per-user nudge settings (kinds on/off, quiet hours, where to push) and the scan lease (docs/NUDGES.md)."""

    __tablename__ = "nudge_states"
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    settings: Mapped[dict] = mapped_column(JSONB, default=dict)
    scanned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    calendar_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str] = mapped_column(Text, default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class PushSubscription(Base):
    """One browser that gets Web Push notifications (docs/NUDGES.md). Tied to the sign-in that turned it on, so signing
    out stops them."""

    __tablename__ = "push_subscriptions"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    session_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    endpoint: Mapped[str] = mapped_column(Text, unique=True)
    p256dh: Mapped[str] = mapped_column(String(200))
    auth: Mapped[str] = mapped_column(String(100))
    mobile: Mapped[bool] = mapped_column(Boolean, default=False)
    failures: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class HealthLink(Base):
    """The key a user's phone sends its health data with (docs/HEALTH.md). Only the key's hash is stored."""

    __tablename__ = "health_links"
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    key_hash: Mapped[str] = mapped_column(String(64), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    last_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    received: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")


class HealthSample(Base):
    """One reading or daily total from the user's phone or tracker, under the name it came with."""

    __tablename__ = "health_samples"
    __table_args__ = (UniqueConstraint("user_id", "ref", name="uq_health_samples_user_ref"), Index("ix_health_samples_user_day", "user_id", "day"))
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    ref: Mapped[str] = mapped_column(String(64))
    metric: Mapped[str] = mapped_column(String(80))
    unit: Mapped[str] = mapped_column(String(40), default="")
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    day: Mapped[date] = mapped_column(Date)
    value: Mapped[float | None] = mapped_column(Float, nullable=True)
    source: Mapped[str] = mapped_column(String(120), default="")
    data: Mapped[dict] = mapped_column(JSONB, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class PushKey(Base):
    """This installation's Web Push signing key (VAPID), made once; the private half is stored encrypted."""

    __tablename__ = "push_keys"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    public: Mapped[str] = mapped_column(String(200))
    private: Mapped[str] = mapped_column(Text)


class AdminItem(Base):
    __tablename__ = "admin_items"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    kind: Mapped[str] = mapped_column(String(40))  # receipt | invoice | bill | subscription
    vendor: Mapped[str] = mapped_column(String(200), default="")
    amount: Mapped[str] = mapped_column(String(40), default="")
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    message_id: Mapped[str] = mapped_column(String(300), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Automation(Base):
    __tablename__ = "automations"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspace_agents.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(200))
    trigger: Mapped[str] = mapped_column(Text)
    trigger_type: Mapped[str] = mapped_column(String(20), default="schedule")
    webhook_secret_hash: Mapped[str | None] = mapped_column(String(64))
    condition: Mapped[str] = mapped_column(Text, default="")
    action: Mapped[str] = mapped_column(Text)
    requires_approval: Mapped[bool] = mapped_column(Boolean, default=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # Watches (app/automations/watches.py): how often a page is checked, and what the last check saw.
    every_minutes: Mapped[int] = mapped_column(Integer, default=60)
    state: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class MailSubscription(Base):
    """A Microsoft Graph subscription that tells us when a mailbox gets new mail. See inbox/push.py."""

    __tablename__ = "mail_subscriptions"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    connector_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("connectors.id", ondelete="CASCADE"), unique=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    subscription_id: Mapped[str] = mapped_column(String(200), unique=True)
    client_state_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class WebhookDelivery(Base):
    """Idempotency record connecting an inbound webhook delivery to its agent job."""

    __tablename__ = "webhook_deliveries"
    __table_args__ = (UniqueConstraint("automation_id", "event_id"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    automation_id: Mapped[int] = mapped_column(ForeignKey("automations.id", ondelete="CASCADE"), index=True)
    event_id: Mapped[str] = mapped_column(String(255))
    job_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agent_jobs.id", ondelete="CASCADE"), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ScheduledTask(Base):
    __tablename__ = "scheduled_tasks"
    __table_args__ = (Index("ix_scheduled_tasks_due", "status", "next_run_at"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspace_agents.id", ondelete="CASCADE"), index=True
    )
    chat_session_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("chat_sessions.id", ondelete="SET NULL"), index=True
    )
    title: Mapped[str] = mapped_column(String(200))
    instruction: Mapped[str] = mapped_column(Text)
    prompt: Mapped[str] = mapped_column(Text, default="")
    schedule_kind: Mapped[str] = mapped_column(String(20), default="once")
    interval_minutes: Mapped[int | None] = mapped_column(Integer)
    schedule_label: Mapped[str] = mapped_column(String(120), default="")
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_result: Mapped[str] = mapped_column(Text, default="")
    last_error: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="active")
    connected_apps: Mapped[list[str]] = mapped_column(ARRAY(String), default=list)
    run_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class AgentFeedback(Base):
    """A thumbs up or down on one agent reply (app/quality): the user's own measure of how an agent is doing, and the
    source of new agent test cases (evals/from_feedback.py). One per (session, turn, agent); rating 0 is never stored."""

    __tablename__ = "agent_feedback"
    __table_args__ = (
        UniqueConstraint("user_id", "session_id", "request_id", "agent_key", name="uq_agent_feedback_turn"),
        Index("ix_agent_feedback_user_created", "user_id", "created_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    agent_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    agent_key: Mapped[str] = mapped_column(String(64), default="")  # agent id, or "" when unknown (unique key part)
    session_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    request_id: Mapped[str] = mapped_column(String(64), default="")
    rating: Mapped[int] = mapped_column(Integer, default=0)  # 1 = good, -1 = bad
    reasons: Mapped[list] = mapped_column(JSONB, default=list)
    note: Mapped[str] = mapped_column(Text, default="")
    prompt: Mapped[str] = mapped_column(Text, default="")
    reply: Mapped[str] = mapped_column(Text, default="")
    tools: Mapped[list] = mapped_column(JSONB, default=list)
    history: Mapped[list] = mapped_column(JSONB, default=list)  # the turns before, for a test case
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class AgentLesson(Base):
    """A lesson an agent proposes from a thumbs-down (app/quality/lessons.py). The user accepts it (it joins the
    agent's ``lessons``), edits it first, or dismisses it."""

    __tablename__ = "agent_lessons"
    __table_args__ = (Index("ix_agent_lessons_user_status", "user_id", "status"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    agent_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("workspace_agents.id", ondelete="CASCADE"), index=True)
    feedback_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    text: Mapped[str] = mapped_column(Text, default="")
    why: Mapped[str] = mapped_column(Text, default="")  # what the user said went wrong
    status: Mapped[str] = mapped_column(String(20), default="proposed")  # proposed | accepted | dismissed
    source: Mapped[str] = mapped_column(String(20), default="feedback")  # feedback | manual
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ScheduledRun(Base):
    """One run of a scheduled task (app/tasks/service.py execute_task): the Routines dashboard and its failure list.

    ``status``: succeeded | failed | needs_approval (the run parked a background job for an approval; the job's own
    status then decides the outcome). ``trigger``: schedule | manual | earlier (rebuilt from a task's last run).
    """

    __tablename__ = "scheduled_runs"
    __table_args__ = (Index("ix_scheduled_runs_user_started", "user_id", "started_at"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    task_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("scheduled_tasks.id", ondelete="CASCADE"), index=True)
    agent_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    session_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    status: Mapped[str] = mapped_column(String(20), default="succeeded")
    trigger: Mapped[str] = mapped_column(String(20), default="schedule")
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[str] = mapped_column(Text, default="")


class ComputerTurn(Base):
    """One lazy computer allocation. Partition by tenant for bounded daily usage queries."""
    __tablename__ = "job_computer_turns"
    __table_args__ = (Index("ix_computer_turn_day", "user_id", "started_at"),
                      {"postgresql_partition_by": "HASH (user_id)"})
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    token: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    provider: Mapped[str] = mapped_column(String(32))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    seconds: Mapped[float] = mapped_column(Float, default=0)


for _bucket in range(16):
    event.listen(ComputerTurn.__table__, "after_create", DDL(
        f"CREATE TABLE job_computer_turns_{_bucket} PARTITION OF job_computer_turns "
        f"FOR VALUES WITH (MODULUS 16, REMAINDER {_bucket})"
    ).execute_if(dialect="postgresql"))


class ComputerLease(Base):
    __tablename__ = "job_computer_leases"
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    token: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)


class AgentJob(Base):
    """A background agent run (coding work, delegated sub-tasks, scheduled runs). See app/jobs."""

    __tablename__ = "agent_jobs"
    __table_args__ = (Index("ix_agent_jobs_status_created", "status", "created_at"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    agent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspace_agents.id", ondelete="SET NULL"), index=True
    )
    session_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("chat_sessions.id", ondelete="SET NULL"), index=True
    )
    parent_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("agent_jobs.id", ondelete="CASCADE"), index=True
    )
    root_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    depth: Mapped[int] = mapped_column(Integer, default=1)
    role: Mapped[str] = mapped_column(String(20), default="coder")  # planner | coder | reviewer | worker
    kind: Mapped[str] = mapped_column(String(20), default="chat")  # chat | delegate | scheduled
    title: Mapped[str] = mapped_column(String(200), default="")
    prompt: Mapped[str] = mapped_column(Text, default="")
    # queued | running | waiting_approval | waiting_children | done | failed | cancelled
    status: Mapped[str] = mapped_column(String(20), default="queued")
    result: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[str] = mapped_column(Text, default="")
    meta: Mapped[dict] = mapped_column(JSONB, default=dict)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    pool_hint: Mapped[str | None] = mapped_column(String(20))
    dispatch_key: Mapped[str | None] = mapped_column(String(200))
    lease_token: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    available_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    computer_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    execution_provider: Mapped[str | None] = mapped_column(String(32))
    scheduled_task_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("scheduled_tasks.id", ondelete="SET NULL")
    )
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class JobEvent(Base):
    """Timeline entries for a job tree: steps, plans, diffs, test output, PR links, approvals, results."""

    __tablename__ = "job_events"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    job_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agent_jobs.id", ondelete="CASCADE"), index=True)
    root_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    agent_name: Mapped[str] = mapped_column(String(80), default="")
    # step | plan | diff | test | pr | message | approval | result | error | status
    kind: Mapped[str] = mapped_column(String(20), default="step")
    text: Mapped[str] = mapped_column(Text, default="")
    data: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class JobTraceStep(Base):
    """One step of a background job as the user can inspect it afterwards (docs/RUN_TRACES.md): which tool ran, the
    model's reasoning just before it, the inputs (secrets hidden), a short result, whether it worked, how long it took
    and, for browser and computer tools, a small screenshot in storage."""

    __tablename__ = "job_trace_steps"
    __table_args__ = (Index("ix_job_trace_steps_job_started", "job_id", "started_at"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    job_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agent_jobs.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    i: Mapped[int] = mapped_column(Integer, default=0)
    agent_name: Mapped[str] = mapped_column(String(80), default="")
    kind: Mapped[str] = mapped_column(String(20), default="tool")  # tool | reply
    tool: Mapped[str] = mapped_column(String(120), default="")
    action: Mapped[str] = mapped_column(Text, default="")
    why: Mapped[str] = mapped_column(Text, default="")
    args: Mapped[dict] = mapped_column(JSONB, default=dict)
    result: Mapped[str] = mapped_column(Text, default="")
    ok: Mapped[bool] = mapped_column(Boolean, default=True)
    error: Mapped[str] = mapped_column(Text, default="")
    ms: Mapped[int] = mapped_column(Integer, default=0)
    shot: Mapped[str] = mapped_column(String(300), default="")
    browser_run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class MemoryPassage(Base):
    """A standing fact (a claim) about the user's world. Postgres is canonical.

    Memory belongs to the user: a fact with scope "user" is read by all of that user's agents (agent_id only records
    which agent wrote it). Scope "agent" is a note about how one agent works, read by that agent only. "user_shared"
    is the old name for "user". Every query filters on user_id; users never see each other's rows.
    """

    __tablename__ = "memory_passages"
    __table_args__ = (
        Index("ix_memory_passages_user_agent_status", "user_id", "agent_id", "status"),
        Index("ix_memory_passages_user_status_scope", "user_id", "status", "scope"),
        Index("ix_memory_passages_user_subject_predicate", "user_id", "subject_entity_id", "predicate"),
        Index("ix_memory_passages_tsv", "search_tsv", postgresql_using="gin"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    agent_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("workspace_agents.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(20))  # archival | episodic
    text: Mapped[str] = mapped_column(Text)
    embedding = mapped_column(Vector(DIMS), nullable=True)
    scope: Mapped[str] = mapped_column(String(20), default="agent")  # agent | user | user_shared (old name for user)
    status: Mapped[str] = mapped_column(String(20), default="active")  # active | superseded | deleted
    source_session_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    source_message_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    supersedes_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    # Claim fields: who the fact is about (None = the user), what kind of fact it is ("lives_in", "works_at"; a new
    # fact with the same subject and predicate replaces the old one), how far to trust it, and when it held.
    subject_entity_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("memory_entities.id", ondelete="SET NULL"), nullable=True
    )
    predicate: Mapped[str] = mapped_column(String(80), default="")
    trust: Mapped[str] = mapped_column(String(20), default="user_said")  # user_said | inferred | third_party
    confidence: Mapped[float] = mapped_column(Float, default=0.8)
    reinforced: Mapped[int] = mapped_column(Integer, default=1)
    valid_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_confirmed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # The user asked for this to be remembered: it is in every prompt, not only when a search finds it.
    pinned: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    # The agent that learned it, when known: agent_id is the user's default agent for every shared fact. It decides whether
    # the fact may go to Memoryx (memory_engine/memoryx.py).
    written_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    search_tsv = mapped_column(TSVECTOR, Computed("to_tsvector('simple', coalesce(text, ''))", persisted=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class MemoryEntity(Base):
    """A person, organisation, project, place or topic in one user's world. Never shared between users."""

    __tablename__ = "memory_entities"
    __table_args__ = (Index("ix_memory_entities_user_kind", "user_id", "kind"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20), default="person")  # person | org | project | place | topic
    name: Mapped[str] = mapped_column(String(200), default="")
    org_id: Mapped[int | None] = mapped_column(BigInteger, ForeignKey("memory_entities.id", ondelete="SET NULL"), nullable=True)
    salience: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String(20), default="active")  # active | merged | deleted
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # Learned from the user's mail and calendar (memory_engine/learn.py): how often and how recently they interact.
    mail_in: Mapped[int] = mapped_column(Integer, default=0)  # emails from this person to the user
    mail_out: Mapped[int] = mapped_column(Integer, default=0)  # emails the user sent them (to or cc)
    meetings: Mapped[int] = mapped_column(Integer, default=0)
    last_interaction_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # A short card about this person, rewritten (never appended to) by the nightly pass from their facts.
    summary: Mapped[str] = mapped_column(Text, default="")
    card_built_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class AgentUsageDaily(Base):
    """What one agent used on one day, per model (app/agent/meter.py). Feeds per-agent budgets (app/budgets)."""

    __tablename__ = "agent_usage_daily"
    __table_args__ = (UniqueConstraint("agent_id", "day", "model", name="uq_agent_usage_daily"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    agent_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)  # no FK: a deleted agent's history is harmless
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    day: Mapped[date] = mapped_column(Date)
    model: Mapped[str] = mapped_column(String(80))
    calls: Mapped[int] = mapped_column(Integer, default=0)
    input_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    cached_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    output_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    units: Mapped[float] = mapped_column(Float, default=0.0)


class UsageDaily(Base):
    """What one user used on one day, per feature and model (app/agent/meter.py). Never shared between users."""

    __tablename__ = "usage_daily"
    __table_args__ = (UniqueConstraint("user_id", "day", "feature", "model", name="uq_usage_daily"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    day: Mapped[date] = mapped_column(Date)
    feature: Mapped[str] = mapped_column(String(20))  # chat | inbox | memory | jobs | other
    model: Mapped[str] = mapped_column(String(80))  # a model name, or "search" / "computer:starts" / "computer:minutes"
    calls: Mapped[int] = mapped_column(Integer, default=0)
    input_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    cached_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    output_tokens: Mapped[int] = mapped_column(BigInteger, default=0)
    units: Mapped[float] = mapped_column(Float, default=0.0)


class MemoryChange(Base):
    """One change memory made on its own (merge, supersede, fade, card rewrite…), so the user can see what it learned
    and why, and undo it. Never shared between users."""

    __tablename__ = "memory_changes"
    __table_args__ = (Index("ix_memory_changes_user_created", "user_id", "created_at"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"))
    op: Mapped[str] = mapped_column(String(20))  # add | supersede | merge | dedupe | fade | card | self | forget
    target: Mapped[str] = mapped_column(String(60), default="")  # fact:<id> | entity:<id>
    before: Mapped[str] = mapped_column(Text, default="")
    after: Mapped[str] = mapped_column(Text, default="")
    reason: Mapped[str] = mapped_column(String(300), default="")
    undone_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class MemoryRelation(Base):
    """Two of one user's entities seen together (e.g. in the same meetings). Never shared between users."""

    __tablename__ = "memory_relations"
    __table_args__ = (UniqueConstraint("user_id", "a_id", "b_id", "kind", name="uq_memory_relation"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    a_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("memory_entities.id", ondelete="CASCADE"), index=True)
    b_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("memory_entities.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20), default="met_with")
    count: Mapped[int] = mapped_column(Integer, default=0)
    last_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MemorySeen(Base):
    """A mail message or calendar event already learned from, so it is counted once per user."""

    __tablename__ = "memory_seen"
    __table_args__ = (UniqueConstraint("user_id", "kind", "ref", name="uq_memory_seen"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20))  # mail_in | mail_out | event
    ref: Mapped[str] = mapped_column(String(300))
    seen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class MemoryLearnerState(Base):
    """When each learning job last ran for a user, and a lease so only one API instance runs it at a time."""

    __tablename__ = "memory_learner_state"
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    job: Mapped[str] = mapped_column(String(40), primary_key=True)
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str] = mapped_column(Text, default="")


class MemoryEntityAlias(Base):
    """How an entity is recognised: an email address, a name, or (for an organisation) an email domain.

    Unique per user, so two writes at the same time can't create the same person twice; different users can each
    have their own entity for the same address."""

    __tablename__ = "memory_entity_aliases"
    __table_args__ = (UniqueConstraint("user_id", "kind", "value", name="uq_memory_alias_user_kind_value"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    entity_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("memory_entities.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20))  # email | name | domain
    value: Mapped[str] = mapped_column(String(320))  # lower-cased


class MemoryExtractJob(Base):
    """Async persona/fact extraction after a chat or job turn. Not an AgentJob (no computer lock)."""

    __tablename__ = "memory_extract_jobs"
    __table_args__ = (
        UniqueConstraint("request_id", "agent_id"),
        Index("ix_memory_extract_jobs_status", "status", "created_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    agent_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workspace_agents.id", ondelete="CASCADE"), index=True)
    session_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    request_id: Mapped[str] = mapped_column(String(64), default="")
    status: Mapped[str] = mapped_column(String(20), default="queued")  # queued | running | done | failed
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    payload: Mapped[dict] = mapped_column(JSONB, default=dict)
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class AgentSkill(Base):
    """A saved or taught workflow for one bot. Teaching records the screen plus optional, user-started narration."""

    __tablename__ = "agent_skills"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    agent_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    name: Mapped[str] = mapped_column(String(160))
    kind: Mapped[str] = mapped_column(String(20), default="saved")  # saved | taught
    steps: Mapped[list] = mapped_column(JSONB, default=list)
    instruction: Mapped[str] = mapped_column(Text, default="")
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    # Taught skills are saved while recording: recording -> writing -> ready. ``error`` holds a failed write-up.
    status: Mapped[str] = mapped_column(String(20), default="ready")
    error: Mapped[str] = mapped_column(Text, default="")
    transcript: Mapped[list] = mapped_column(JSONB, default=list)  # narration segments {t, t_end, text}
    frames: Mapped[list] = mapped_column(JSONB, default=list)  # key screenshots {t, jpeg (base64)}
    notes: Mapped[list] = mapped_column(JSONB, default=list)
    auto_named: Mapped[bool] = mapped_column(Boolean, default=False)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # A flow edited in the app (app/skills/flow.py). Empty: the flow comes from the instruction's numbered steps.
    flow: Mapped[dict] = mapped_column(JSONB, default=dict)
    # Claude-format skills (app/skills/claude_format.py): when to use it, where it came from (pinned commit), and its
    # supporting text files [{path, size, text}]. Empty for saved and taught skills.
    description: Mapped[str] = mapped_column(Text, default="")
    source: Mapped[dict] = mapped_column(JSONB, default=dict)
    files: Mapped[list] = mapped_column(JSONB, default=list)


class TaskSkillState(Base):
    """Which skill one task (a chat turn's thread or a background job) is following and how far it got.

    ``task_key`` isolates concurrent tasks: ``job:<job id>`` or ``chat:<session id>:<agent id>``. A handover to another
    agent creates a child row (``parent_id``) that starts from the same skill and step; its result is written back.
    """

    __tablename__ = "task_skill_states"
    __table_args__ = (Index("ix_task_skill_states_user_key", "user_id", "task_key"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    agent_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    task_key: Mapped[str] = mapped_column(String(200))
    session_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    skill_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    skill_name: Mapped[str] = mapped_column(String(160), default="")
    skill_version: Mapped[str] = mapped_column(String(40), default="")  # the skill's updated_at when chosen
    # active | handed_off | done | failed | dropped
    status: Mapped[str] = mapped_column(String(20), default="active")
    step_index: Mapped[int] = mapped_column(Integer, default=0)  # steps done so far (0 = not started)
    step_count: Mapped[int] = mapped_column(Integer, default=0)
    notes: Mapped[list] = mapped_column(JSONB, default=list)  # {at, text, by}
    artifacts: Mapped[list] = mapped_column(JSONB, default=list)  # {at, label, value, by}
    # The run through the skill's flow (app/skills/flow.py): its nodes, each pending or passed, and the current one.
    flow: Mapped[dict] = mapped_column(JSONB, default=dict)
    result: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class InboxItem(Base):
    """Triaged inbox card: classification, thread-aware draft, and user action state."""

    __tablename__ = "inbox_items"
    __table_args__ = (UniqueConstraint("user_id", "message_id"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    connector_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    message_id: Mapped[str] = mapped_column(String(300))
    thread_id: Mapped[str] = mapped_column(String(300), default="")
    subject: Mapped[str] = mapped_column(String(500), default="")
    sender: Mapped[str] = mapped_column(String(400), default="")
    to_header: Mapped[str] = mapped_column(String(1000), default="")
    cc_header: Mapped[str] = mapped_column(String(1000), default="")
    recipient_role: Mapped[str] = mapped_column(String(12), default="to")
    received_at: Mapped[str] = mapped_column(String(80), default="")
    snippet: Mapped[str] = mapped_column(Text, default="")
    classification: Mapped[str] = mapped_column(String(20), default="")  # reply | respond | discard
    summary: Mapped[str] = mapped_column(Text, default="")
    key_points: Mapped[list] = mapped_column(JSONB, default=list)
    draft: Mapped[str] = mapped_column(Text, default="")
    # The assistant's own draft, kept when the user edits it, so the sent reply can teach the voice (inbox/memory_context.py).
    ai_draft: Mapped[str] = mapped_column(Text, default="")
    # From the user's memory at triage: one of their key people, and who the sender is.
    key_person: Mapped[bool] = mapped_column(Boolean, default=False)
    sender_note: Mapped[str] = mapped_column(String(400), default="")
    # A card on the Daily Digest for mail that needs the user (inbox/alerts.py): why, and what the user did with it.
    alert_reason: Mapped[str] = mapped_column(String(20), default="")  # key_contact | urgent | promise
    alert_state: Mapped[str] = mapped_column(String(12), default="")  # new | dismissed | sent
    alerted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # How close the sent reply was to the assistant's draft (1.0 = sent unchanged), and when it was sent.
    sent_similarity: Mapped[float | None] = mapped_column(Float, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending | sent | discarded
    unread: Mapped[bool] = mapped_column(Boolean, default=True)
    seen: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class ResearchPage(Base):
    """One user's cached reading of a public page (research memory, reused across jobs while fresh)."""

    __tablename__ = "research_pages"
    __table_args__ = (UniqueConstraint("user_id", "canonical_url", name="uq_research_pages_user_url"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    canonical_url: Mapped[str] = mapped_column(String(2000))
    url: Mapped[str] = mapped_column(String(2000))
    title: Mapped[str] = mapped_column(String(300), default="")
    text: Mapped[str] = mapped_column(Text, default="")  # readable text, clipped
    note: Mapped[str] = mapped_column(Text, default="")  # last extractive note
    links: Mapped[list] = mapped_column(JSONB, default=list)  # [[url, anchor], ...] for re-crawling without a fetch
    goal: Mapped[str] = mapped_column(String(500), default="")  # goal of the crawl that last read it
    embedding = mapped_column(Vector(DIMS), nullable=True)
    fetched_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)


class ResearchSummary(Base):
    """What a research crawl or job concluded, searchable by later jobs of the same user."""

    __tablename__ = "research_summaries"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    crawl_id: Mapped[str] = mapped_column(String(40), default="")
    job_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    goal: Mapped[str] = mapped_column(String(500), default="")
    summary: Mapped[str] = mapped_column(Text, default="")
    sources: Mapped[list] = mapped_column(JSONB, default=list)
    embedding = mapped_column(Vector(DIMS), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)


class RunCheckpoint(Base):
    """LangGraph checkpoints of a running background job, so a restart can continue it. See agent/run_store."""

    __tablename__ = "run_checkpoints"
    thread_id: Mapped[str] = mapped_column(String(120), primary_key=True)
    ns: Mapped[str] = mapped_column(String(300), primary_key=True, default="")
    checkpoint_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    parent_id: Mapped[str | None] = mapped_column(String(64))
    checkpoint_type: Mapped[str] = mapped_column(String(32))
    checkpoint: Mapped[bytes] = mapped_column(LargeBinary)
    meta: Mapped[bytes] = mapped_column(LargeBinary)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)


class RunCheckpointWrite(Base):
    """A write made during a checkpoint's step. Its own table because it can arrive before the checkpoint's row."""

    __tablename__ = "run_checkpoint_writes"
    __table_args__ = (
        UniqueConstraint("thread_id", "ns", "checkpoint_id", "task", "idx", name="uq_run_checkpoint_writes"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    thread_id: Mapped[str] = mapped_column(String(120), index=True)
    ns: Mapped[str] = mapped_column(String(300), default="")
    checkpoint_id: Mapped[str] = mapped_column(String(64))
    task: Mapped[str] = mapped_column(String(64))
    idx: Mapped[int] = mapped_column(Integer)
    channel: Mapped[str] = mapped_column(String(300))
    value_type: Mapped[str] = mapped_column(String(32))
    value: Mapped[bytes] = mapped_column(LargeBinary)


class WorkflowCheckpoint(Base):
    """Durable copy of one task's working memory. Redis holds the hot copy; this row survives a restart."""

    __tablename__ = "workflow_checkpoints"
    __table_args__ = (UniqueConstraint("user_id", "task_key", name="uq_workflow_checkpoints_task"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    agent_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    task_key: Mapped[str] = mapped_column(String(200))
    session_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    context: Mapped[dict] = mapped_column(JSONB, default=dict)
    browser: Mapped[dict] = mapped_column(JSONB, default=dict)
    variables: Mapped[dict] = mapped_column(JSONB, default=dict)
    progress: Mapped[dict] = mapped_column(JSONB, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class MemoryEpisode(Base):
    """One past experience: what happened, what was done, and how it turned out. Postgres is canonical."""

    __tablename__ = "memory_episodes"
    __table_args__ = (Index("ix_memory_episodes_user_agent", "user_id", "agent_id", "status"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    agent_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), index=True)
    group_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    scope: Mapped[str] = mapped_column(String(20), default="agent")  # agent | group | user_shared
    status: Mapped[str] = mapped_column(String(20), default="active")
    observation: Mapped[str] = mapped_column(Text, default="")
    thoughts: Mapped[str] = mapped_column(Text, default="")
    action: Mapped[str] = mapped_column(Text, default="")
    result: Mapped[str] = mapped_column(Text, default="")
    feedback: Mapped[str] = mapped_column(Text, default="")
    outcome: Mapped[str] = mapped_column(String(20), default="")  # completed | failed | corrected
    embedding = mapped_column(Vector(DIMS), nullable=True)
    source_session_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class SemanticDocument(Base):
    """Full source text for a business fact, policy, email, or other document. Chunks are only the search index."""

    __tablename__ = "semantic_documents"
    __table_args__ = (Index("ix_semantic_documents_user", "user_id", "status"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), ForeignKey("users.id", ondelete="CASCADE"), index=True)
    agent_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    group_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    scope: Mapped[str] = mapped_column(String(20), default="agent")
    source: Mapped[str] = mapped_column(String(40), default="fact")  # fact | email | document | policy
    title: Mapped[str] = mapped_column(Text, default="")
    body: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(20), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class SemanticChunk(Base):
    """Search index over a semantic document. The document row keeps the full text."""

    __tablename__ = "semantic_chunks"
    __table_args__ = (Index("ix_semantic_chunks_document", "document_id"),)
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    document_id: Mapped[int] = mapped_column(ForeignKey("semantic_documents.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    text: Mapped[str] = mapped_column(Text, default="")
    embedding = mapped_column(Vector(DIMS), nullable=True)


class AgentSkillVersion(Base):
    """Immutable copy of a skill. A task pins the revision it started with."""

    __tablename__ = "agent_skill_versions"
    __table_args__ = (UniqueConstraint("skill_id", "revision", name="uq_agent_skill_versions"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    skill_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), index=True)
    revision: Mapped[int] = mapped_column(Integer, default=1)
    name: Mapped[str] = mapped_column(String(160), default="")
    kind: Mapped[str] = mapped_column(String(20), default="saved")
    steps: Mapped[list] = mapped_column(JSONB, default=list)
    instruction: Mapped[str] = mapped_column(Text, default="")
    flow: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ChannelLink(Base):
    """A messaging address (a WhatsApp number, a Telegram/Slack/... user id, an email) linked to one user. See app/channels."""

    __tablename__ = "channel_links"
    __table_args__ = (UniqueConstraint("channel", "address", name="uq_channel_links_address"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    channel: Mapped[str] = mapped_column(String(20), default="whatsapp")
    address: Mapped[str] = mapped_column(String(320))  # E.164 for WhatsApp; the platform's sender id elsewhere
    display_name: Mapped[str] = mapped_column(String(120), default="")
    sticky_agent_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    room_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))  # an AgentGroup set with /room
    last_inbound_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    outbox: Mapped[list] = mapped_column(JSONB, default=list)  # messages held until the 24h window reopens
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ChannelPref(Base):
    """Per-user channel settings: the default channel that receives proactive messages (docs/CHANNELS.md)."""

    __tablename__ = "channel_prefs"
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    default_channel: Mapped[str] = mapped_column(String(20), default="")  # "" = no proactive channel messages
    data: Mapped[dict] = mapped_column(JSONB, default=dict)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ChannelInstall(Base):
    """A workspace that installed a Checkme bot (Slack, Teams): its id and the bot token, encrypted. See app/channels."""

    __tablename__ = "channel_installs"
    channel: Mapped[str] = mapped_column(String(20), primary_key=True)
    team_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    team_name: Mapped[str] = mapped_column(String(200), default="")
    token_enc: Mapped[str] = mapped_column(Text, default="")
    meta: Mapped[dict] = mapped_column(JSONB, default=dict)
    installed_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ChannelLinkCode(Base):
    """A short-lived one-time code the user sends from WhatsApp ("link CODE") to link their number."""

    __tablename__ = "channel_link_codes"
    code: Mapped[str] = mapped_column(String(16), primary_key=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    channel: Mapped[str] = mapped_column(String(20), default="whatsapp")
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ChannelInbound(Base):
    """Provider message ids already accepted, so webhook retries are processed once."""

    __tablename__ = "channel_inbound"
    message_id: Mapped[str] = mapped_column(String(160), primary_key=True)
    channel: Mapped[str] = mapped_column(String(20), default="whatsapp")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Meeting(Base):
    """A meeting Lumio listened to (docs/MEETINGS.md): live transcript, questions asked during it, notes, and the
    brief prepared beforehand. Audio is never stored, only the text."""

    __tablename__ = "meetings"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    title: Mapped[str] = mapped_column(String(300), default="")
    source: Mapped[str] = mapped_column(String(20), default="mic")  # mic | tab | desktop | bot
    status: Mapped[str] = mapped_column(String(20), default="recording")  # planned | recording | done
    event: Mapped[dict] = mapped_column(JSONB, default=dict)  # the calendar event it was prepared from
    brief: Mapped[str] = mapped_column(Text, default="")
    transcript: Mapped[list] = mapped_column(JSONB, default=list)  # [{seq, at, text}]
    questions: Mapped[list] = mapped_column(JSONB, default=list)  # [{q, a, at, spoken}]
    notes: Mapped[dict] = mapped_column(JSONB, default=dict)
    bot: Mapped[dict] = mapped_column(JSONB, default=dict)  # the meeting bot, if one was sent (app/meetings/bot.py)
    seconds: Mapped[float] = mapped_column(Float, default=0.0)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class MemorySync(Base):
    """One saved memory's copy in one Memoryx project (memory_engine/memoryx.py). It holds no text, only which memory it
    is and the id Memoryx gave it. agent_id is set for a note only that agent reads."""

    __tablename__ = "memory_sync"
    __table_args__ = (
        UniqueConstraint("knowledge_base_id", "user_id", "kind", "source_id", "part", name="uq_memory_sync_source"),
        Index("ix_memory_sync_due", "status", "next_at"),
        Index("ix_memory_sync_user", "user_id", "knowledge_base_id", "remote_id"),
    )
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    knowledge_base_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("knowledge_bases.id", ondelete="CASCADE"))
    target: Mapped[str] = mapped_column(String(620))  # "<address>|<project>" the ids belong to
    kind: Mapped[str] = mapped_column(String(10))  # fact | episode | chat (one turn)
    source_id: Mapped[int] = mapped_column(BigInteger)  # for a chat turn, the reply's message id
    written_by: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)  # for a chat turn, who replied
    part: Mapped[int] = mapped_column(Integer, default=0)  # a long memory is sent in pieces
    agent_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    remote_id: Mapped[int | None] = mapped_column(BigInteger, nullable=True)
    op: Mapped[str] = mapped_column(String(10), default="save")  # save | delete
    status: Mapped[str] = mapped_column(String(10), default="pending")  # pending | done | skipped
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    error: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class MemoryErasure(Base):
    """An identity still to be erased from Memoryx after an account or agent was deleted. It must outlive both, and the
    link they used, so it has no user_id and keeps its own copy of the encrypted key until Memoryx confirms."""

    __tablename__ = "memory_erasures"
    id: Mapped[int] = mapped_column(BigInteger, primary_key=True, autoincrement=True)
    base_url: Mapped[str] = mapped_column(String(500))
    project_id: Mapped[str] = mapped_column(String(100))
    key_enc: Mapped[str] = mapped_column(Text)
    identity: Mapped[str] = mapped_column(String(120))
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, index=True)
    error: Mapped[str] = mapped_column(String(300), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class Workflow(Base):
    """One agent or a team of agents that runs a piece of repetitive work (docs/AGENT_BUILDER.md).

    steps: [{id, name, agent_id, role, instruction}]; merge: {agent_id, role, instruction} for parallel runs;
    trigger: {type: manual | schedule | webhook, schedule: {kind, at, weekday, every_minutes}}."""

    __tablename__ = "workflows"
    __table_args__ = (Index("ix_workflows_due", "enabled", "next_run_at"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    mode: Mapped[str] = mapped_column(String(20), default="sequential")  # single | sequential | parallel
    steps: Mapped[list] = mapped_column(JSONB, default=list)
    merge: Mapped[dict] = mapped_column(JSONB, default=dict)
    trigger: Mapped[dict] = mapped_column(JSONB, default=dict)
    webhook_secret_hash: Mapped[str | None] = mapped_column(String(64))
    template_key: Mapped[str] = mapped_column(String(60), default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    # Settings that later phases add without a column each: {"memory": bool, ...} (app/workflows/service.py OPTIONS).
    options: Mapped[dict] = mapped_column(JSONB, default=dict)
    # What the workflow keeps between runs when options.memory is on: [{"text", "at", "run_id"}], newest first.
    notes: Mapped[list] = mapped_column(JSONB, default=list)
    next_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_run_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class WorkflowSeen(Base):
    """Items a workflow's dedup step has already let through, by key hash (app/workflows/blocks.py dedup). Written
    when a run succeeds, so a failed run sees the same items again."""

    __tablename__ = "workflow_seen"
    __table_args__ = (UniqueConstraint("workflow_id", "step_id", "key_hash"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    workflow_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflows.id", ondelete="CASCADE"), index=True)
    step_id: Mapped[str] = mapped_column(String(40))
    key_hash: Mapped[str] = mapped_column(String(32))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class ApiConnection(Base):
    """A saved HTTP API an agent can call with the http_request tool (docs/AGENT_BUILDER.md "API connections").

    The auth header's value is encrypted (app.security.encrypt). Requests stay on base_url's host and path, use only
    allowed_methods, and anything other than GET or HEAD asks for approval like any write."""

    __tablename__ = "api_connections"
    __table_args__ = (UniqueConstraint("user_id", "slug"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    slug: Mapped[str] = mapped_column(String(60))
    description: Mapped[str] = mapped_column(Text, default="")
    base_url: Mapped[str] = mapped_column(String(500))
    auth_header: Mapped[str] = mapped_column(String(80), default="")
    auth_value_enc: Mapped[str | None] = mapped_column(Text)
    allowed_methods: Mapped[list] = mapped_column(JSONB, default=list)
    # Agents that may use it; empty means every agent of the user.
    agent_ids: Mapped[list] = mapped_column(JSONB, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class WorkflowRun(Base):
    """One run of a workflow, with each step's input, output, timing and conversation (docs/AGENT_BUILDER.md)."""

    claim_token: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    __tablename__ = "workflow_runs"
    __table_args__ = (Index("ix_workflow_runs_wf_created", "workflow_id", "created_at"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    workflow_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("workflows.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    trigger: Mapped[str] = mapped_column(String(20), default="manual")  # manual | schedule | webhook
    # queued | running | waiting_approval (parked until a step's approval is answered) | succeeded | failed |
    # needs_approval | awaiting_approval (before it starts) | declined | expired
    status: Mapped[str] = mapped_column(String(20), default="queued")
    input: Mapped[str] = mapped_column(Text, default="")
    output: Mapped[str] = mapped_column(Text, default="")
    error: Mapped[str] = mapped_column(Text, default="")
    steps: Mapped[list] = mapped_column(JSONB, default=list)
    meta: Mapped[dict] = mapped_column(JSONB, default=dict)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Written while a process runs it; a stale one means that process stopped and the run resumes (runner.recover_runs).
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)


class KnowledgeBase(Base):
    """A linked Memoryx project: the organisation's documents, wiki and knowledge graph, searched with citations by the
    org_knowledge tool (docs/ORG_KNOWLEDGE.md). Linked to a team (every member's agents use it; admins manage it) or,
    with no team, to one user. The service key is encrypted (app.security.encrypt) and never sent back to the page."""

    __tablename__ = "knowledge_bases"
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)  # who linked it
    team_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(80))
    description: Mapped[str] = mapped_column(Text, default="")
    base_url: Mapped[str] = mapped_column(String(500))
    project_id: Mapped[str] = mapped_column(String(100))
    key_enc: Mapped[str | None] = mapped_column(Text)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_ok_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class MemoryProvider(Base):
    """Where an agent's memory is also kept (docs/ORG_KNOWLEDGE.md "Memory provider"). A row with no agent is the
    user's default; a row for an agent overrides it. provider "lumio" is built-in only; "memoryx" also saves to and
    recalls from a linked Memoryx project. Lumio's own memory is always kept as well, as the fallback."""

    __tablename__ = "memory_providers"
    __table_args__ = (Index("ix_memory_providers_user_agent", "user_id", "agent_id"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("workspace_agents.id", ondelete="CASCADE"))
    provider: Mapped[str] = mapped_column(String(12), default="lumio")
    knowledge_base_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("knowledge_bases.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class ProcessingCost(Base):
    """One execution attempt, including failures. Never stores prompt or answer text."""
    __tablename__ = "processing_costs"
    __table_args__ = (Index("ix_processing_costs_owner_time", "user_id", "created_at"),)
    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=_uuid)
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now)
    feature: Mapped[str] = mapped_column(String(16))
    cohort: Mapped[str] = mapped_column(String(64))
    mode: Mapped[str] = mapped_column(String(16))
    usage: Mapped[dict] = mapped_column(JSONB)
