"""Pydantic request schemas for GeeFox Desktop API."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from backend.store import DataSourceGroup, MAX_TASK_PARALLELISM


class RuleSaveRequest(BaseModel):
    workflow: dict[str, Any]
    runtimeId: str | None = None
    source: str = "manual"
    note: str = ""
    groupName: str | None = None
    tags: list[str] | None = None
    createVersion: bool = True


class RuleMetaUpdateRequest(BaseModel):
    groupName: str | None = None
    tags: list[str] | None = None


class RuleBatchMetaRequest(BaseModel):
    ruleIds: list[str] = Field(default_factory=list, max_length=500)
    groupName: str | None = None
    setTags: list[str] | None = None
    addTags: list[str] | None = None
    removeTags: list[str] | None = None


class RuleBatchDeleteRequest(BaseModel):
    ruleIds: list[str] = Field(default_factory=list, max_length=500)


class TaskTriggerRequest(BaseModel):
    ruleId: str
    runtimeId: str | None = None
    inputs: dict[str, Any] = Field(default_factory=dict)
    headless: bool | None = None
    proxyMode: Literal["inherit", "default", "profile", "direct"] = "inherit"
    proxyId: str | None = None


class RuntimeUpdateRequest(BaseModel):
    connectionMode: Literal["launch", "local-cdp", "connect"] | None = None
    executablePath: str | None = None
    cdpEndpoint: str | None = None
    userDataDir: str | None = None
    tabIsolation: str | None = None
    headless: bool | None = None
    proxyUrl: str | None = None
    fingerprintConfig: dict[str, Any] | None = None
    extensionConfig: dict[str, Any] | None = None


class RuntimeProbeRequest(BaseModel):
    liveLaunch: bool = False


class ExtensionPairRequest(BaseModel):
    targetBrowser: Literal["auto", "chrome", "edge"] | None = None
    profileDirectory: str | None = None
    executablePath: str | None = None
    runtimeId: str | None = None
    lang: str | None = None


class ExtensionDisconnectRequest(BaseModel):
    closeOwned: bool = False


class SchedulerSettingsPatch(BaseModel):
    recurringMisfirePolicy: Literal["skip", "run_once_if_within", "ask"] | None = None
    misfireGraceMinutes: int | None = Field(default=None, strict=True, ge=0, le=10080)
    detectSleepWakeMisfire: bool | None = None
    startupCatchupDelaySec: int | None = Field(default=None, strict=True, ge=0, le=300)


class TaskSettingsRequest(BaseModel):
    maxParallel: int | None = Field(default=None, strict=True, ge=1, le=MAX_TASK_PARALLELISM)
    captureStepScreenshots: bool | None = None
    skipAgentRunData: bool | None = None
    schedulerSettings: SchedulerSettingsPatch | None = None


class MissedScheduleActionRequest(BaseModel):
    scheduleIds: list[str] | None = None


class AgentThreadSaveRequest(BaseModel):
    title: str = "新对话"
    messages: list[dict[str, Any]] = Field(default_factory=list)
    lastStatus: str = "idle"
    preview: str = ""


class SchedulePreviewRequest(BaseModel):
    mode: str
    config: dict[str, Any] = Field(default_factory=dict)
    timezone: str = "local"
    count: int = Field(default=5, ge=1, le=20)


class ScheduleUpsertRequest(BaseModel):
    name: str | None = None
    ruleId: str
    workflow: dict[str, Any] | None = None
    enabled: bool = True
    mode: str
    config: dict[str, Any] = Field(default_factory=dict)
    timezone: str = "local"
    runtimeId: str | None = None
    inputs: dict[str, Any] = Field(default_factory=dict)
    failureNotifyProfileIds: list[str] | None = None
    headless: bool | None = None
    overlapPolicy: Literal["skip", "queue"] = "skip"
    misfirePolicy: Literal["skip", "run_once_if_within", "ask"] = "skip"
    misfireGraceSec: int = Field(default=1800, ge=0, le=86400)
    proxyMode: Literal["inherit", "default", "profile", "direct"] = "inherit"
    proxyId: str | None = None
    createdBy: str = "user"


class ProxySaveRequest(BaseModel):
    name: str = ""
    protocol: Literal["http", "https", "socks5", "socks5h", "socks4"] = "http"
    host: str = Field(min_length=1, max_length=240)
    port: int = Field(ge=1, le=65535)
    username: str = ""
    password: str | None = None
    clearPassword: bool = False
    bypass: str = ""
    groupName: str = ""
    enabled: bool = True
    isDefault: bool = False


class ProxyUpdateRequest(BaseModel):
    name: str | None = None
    protocol: Literal["http", "https", "socks5", "socks5h", "socks4"] | None = None
    host: str | None = None
    port: int | None = Field(default=None, ge=1, le=65535)
    username: str | None = None
    password: str | None = None
    clearPassword: bool = False
    bypass: str | None = None
    groupName: str | None = None
    enabled: bool | None = None
    isDefault: bool | None = None


class ProxyImportRequest(BaseModel):
    text: str = Field(min_length=1)
    defaultProtocol: Literal["http", "https", "socks5", "socks5h", "socks4"] = "http"
    groupName: str = ""
    enabled: bool = True


class ProxyTestRequest(BaseModel):
    proxyId: str | None = None
    rawLine: str | None = None
    protocol: Literal["http", "https", "socks5", "socks5h", "socks4"] = "http"
    host: str = ""
    port: int = 0
    username: str = ""
    password: str | None = None
    clearPassword: bool = False


class ProxyBatchIdsRequest(BaseModel):
    ids: list[str] = Field(min_length=1)


class ProxyBatchEnabledRequest(ProxyBatchIdsRequest):
    enabled: bool


class ScheduleEnabledRequest(BaseModel):
    enabled: bool


class UpdaterCheckRequest(BaseModel):
    currentVersion: str = Field(min_length=1, max_length=64)
    targetKey: str = Field(min_length=1, max_length=64)
    networkMode: Literal["system", "direct"] = "system"
    source: Literal["auto", "manual"] = "manual"


class UpdaterDownloadRequest(BaseModel):
    networkMode: Literal["system", "direct"] | None = None


class UpdaterCleanupRequest(BaseModel):
    currentVersion: str = Field(min_length=1, max_length=64)


class StorageConfigRequest(BaseModel):
    engine: Literal["sqlite", "mysql", "postgresql"]
    host: str = "127.0.0.1"
    port: int = 3306
    database: str = "geefox"
    username: str = ""
    password: str | None = None
    clearPassword: bool = False
    ssl: bool = False
    tablePrefix: str = ""
    migrateData: bool = True


class OutputTargetSaveRequest(BaseModel):
    name: str = Field(min_length=1, max_length=240)
    kind: Literal["kafka", "rabbitmq", "redis_stream", "webhook"]
    config: dict[str, Any] = Field(default_factory=dict)
    isDefault: bool = False


class OutputTargetUpdateRequest(BaseModel):
    name: str | None = None
    config: dict[str, Any] | None = None
    isDefault: bool | None = None


class OutputTargetTestRequest(BaseModel):
    kind: Literal["kafka", "rabbitmq", "redis_stream", "webhook"]
    targetId: str | None = None
    config: dict[str, Any] = Field(default_factory=dict)


class NotificationTestSendRequest(BaseModel):
    profileId: str | None = None
    values: dict[str, str | bool | int | float | None] = Field(default_factory=dict)
    clearSecrets: list[str] = Field(default_factory=list)


class DataRecordsFilterPayload(BaseModel):
    ids: list[str] | None = None
    query: str = ""
    ruleId: str | None = None
    datasetName: str | None = None
    runId: str | None = None
    triggerSource: str | None = None
    sourceGroup: DataSourceGroup | None = None
    hasDeliveryError: bool | None = None
    dateFrom: str | None = None
    dateTo: str | None = None


class DataRecordsDeleteRequest(DataRecordsFilterPayload):
    deleteCache: bool = True


class DataRecordsExportRequest(DataRecordsFilterPayload):
    format: Literal["xlsx", "csv", "json", "jsonl"] = "xlsx"


class DataRecordsRedeliverRequest(DataRecordsFilterPayload):
    targetId: str
    overrides: dict[str, Any] = Field(default_factory=dict)
    deliveryMode: Literal["per_record", "batch"] = "per_record"
    wrapEnvelope: bool = True

