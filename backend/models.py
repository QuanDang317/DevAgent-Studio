from typing import Any, Dict, List, Literal, Optional
from pydantic import BaseModel, Field, field_validator


def _require_non_blank(v: Optional[str], *, strip: bool = True) -> Optional[str]:
    if v is None:
        return None
    if not v.strip():
        raise ValueError("Giá trị không được để trống hoặc chỉ chứa khoảng trắng.")
    return v.strip() if strip else v


TaskStatus = Literal["todo", "working", "needs_you", "in_review", "done"]
TaskPriority = Literal["low", "medium", "high"]
WorkflowType = Literal["general", "bugfix", "feature", "review", "research", "campaign"]
WorkflowTypeLiteral = WorkflowType
ProjectMemoryCategory = Literal["profile", "architecture", "completed_task", "known_issue", "code_ref"]
ProjectMemoryStatus = Literal["draft", "verified", "stale"]


class AgentUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1)
    role_title: Optional[str] = None
    avatar_emoji: Optional[str] = None
    color: Optional[str] = None
    provider: Optional[str] = None
    model: Optional[str] = None
    fallback_provider: Optional[str] = None
    fallback_model: Optional[str] = None
    system_prompt: Optional[str] = None
    daily_token_limit: Optional[int] = Field(default=None, ge=0)
    daily_request_limit: Optional[int] = Field(default=None, ge=0)
    is_active: Optional[bool] = None
    allowed_tools: Optional[List[str]] = None

    @field_validator("name")
    @classmethod
    def _validate_name(cls, v: Optional[str]) -> Optional[str]:
        return _require_non_blank(v)


class AgentCreate(BaseModel):
    id: str = Field(..., pattern=r"^[a-z0-9_-]{2,32}$")
    name: str = Field(..., min_length=1)
    role: str = "custom"
    role_title: str = "Trợ lý AI"
    avatar_emoji: str = "🤖"
    color: str = "#6366f1"
    provider: str = "gemini"
    model: str = "gemini-3.8-flash"
    fallback_provider: str = "groq"
    fallback_model: str = "llama-3.3-70b-versatile"
    system_prompt: str = "Bạn là một thành viên hữu ích trong Team AI."
    daily_token_limit: int = Field(default=120000, ge=0)
    daily_request_limit: int = Field(default=80, ge=0)
    allowed_tools: Optional[List[str]] = None

    @field_validator("name")
    @classmethod
    def _validate_name(cls, v: str) -> str:
        res = _require_non_blank(v)
        return res if res is not None else ""


class SendMessageRequest(BaseModel):
    content: str = Field(..., min_length=1)
    user_name: Optional[str] = None
    workflow_type: WorkflowType = "general"
    use_worktree: bool = False
    attachments: List[Dict[str, Any]] = Field(default_factory=list)


class RunApprovalRequest(BaseModel):
    decision: str = Field(..., pattern=r"^(approve|reject)$")
    answer: Optional[str] = None


class RunMergeRequest(BaseModel):
    commit_message: Optional[str] = None
    expected_base_sha: Optional[str] = None
    expected_diff_digest: Optional[str] = None


class RunResumeRequest(BaseModel):
    instruction: Optional[str] = None


class TaskCreate(BaseModel):
    title: str = Field(..., min_length=1)
    description: str = ""
    status: TaskStatus = "todo"
    assigned_agent_id: Optional[str] = None
    priority: TaskPriority = "medium"
    created_by: str = "user"

    @field_validator("title")
    @classmethod
    def _validate_title(cls, v: str) -> str:
        res = _require_non_blank(v)
        return res if res is not None else ""


class TaskUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1)
    description: Optional[str] = None
    status: Optional[TaskStatus] = None
    assigned_agent_id: Optional[str] = None
    priority: Optional[TaskPriority] = None

    @field_validator("title")
    @classmethod
    def _validate_title(cls, v: Optional[str]) -> Optional[str]:
        return _require_non_blank(v)


class FileWriteRequest(BaseModel):
    path: str
    content: str
    create_only: bool = False
    expected_mtime: Optional[float] = None


class ApiKeysUpdate(BaseModel):
    gemini_api_key: Optional[str] = None
    groq_api_key: Optional[str] = None
    openrouter_api_key: Optional[str] = None
    ollama_base_url: Optional[str] = None


class AppSettingsUpdate(BaseModel):
    paused: Optional[bool] = None
    max_chain_turns: Optional[int] = Field(default=None, ge=1, le=20)
    auto_fallback: Optional[bool] = None
    daily_token_limit: Optional[int] = Field(default=None, ge=0)
    daily_request_limit: Optional[int] = Field(default=None, ge=0)
    daily_cost_limit: Optional[float] = Field(default=None, ge=0.0)
    user_name: Optional[str] = None
    demo_mode: Optional[bool] = None
    offline_mode: Optional[bool] = None
    offline_model: Optional[str] = Field(default=None, min_length=1, max_length=120)
    terminal_unrestricted: Optional[bool] = None


class WorkspaceSelectRequest(BaseModel):
    path: str
    create_if_missing: bool = False


class WorkspaceMkdirRequest(BaseModel):
    parent: str
    name: str


class ArtifactRef(BaseModel):
    filename: str
    path: str
    size_bytes: int
    file_type: str = "Markdown"
    summary: str = ""


class ProjectMemoryCreate(BaseModel):
    category: ProjectMemoryCategory = "architecture"
    mem_key: str = Field(..., min_length=1, max_length=120)
    title: str = Field(..., min_length=1, max_length=200)
    content: str = Field(..., min_length=1, max_length=8000)
    source_ref: str = ""
    status: ProjectMemoryStatus = "verified"


class ProjectMemoryUpdate(BaseModel):
    title: Optional[str] = Field(default=None, min_length=1, max_length=200)
    content: Optional[str] = Field(default=None, min_length=1, max_length=8000)
    source_ref: Optional[str] = None
    status: Optional[ProjectMemoryStatus] = None


class RunTestsRequest(BaseModel):
    command_id: Optional[str] = None
    custom_target: str = ""
    async_queue: bool = False


class RunRollbackRequest(BaseModel):
    reason: Optional[str] = None


class BackgroundJobActionResponse(BaseModel):
    ok: bool = True
    job: Optional[Dict[str, Any]] = None


class RagIndexRequest(BaseModel):
    use_embeddings: bool = True
    async_queue: bool = False


class RagSearchRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=2000)
    top_k: int = Field(6, ge=1, le=20)
    file_filter: str = ""
    use_embeddings: bool = True


class DatasetProfileRequest(BaseModel):
    path: str = Field(..., min_length=1)
    sample_rows: int = Field(5, ge=1, le=10)
    sheet_name: str = ""


class DatasetSqlRequest(BaseModel):
    sql_query: str = Field(..., min_length=1, max_length=10000)
    dataset_path: str = ""
    sheet_name: str = ""
    export_rel_path: str = ""
    max_rows: int = Field(100, ge=1, le=500)


class MediaTransformRequest(BaseModel):
    input_path: str = Field(..., min_length=1)
    output_path: str = Field(..., min_length=1)
    action: Literal["resize", "crop", "convert", "thumbnail", "watermark", "grid"]
    params: Dict[str, Any] = Field(default_factory=dict)


class MediaGenerateImageRequest(BaseModel):
    prompt: str = Field(..., min_length=1, max_length=4000)
    output_path: str = "assets/generated.png"
    aspect_ratio: Literal["1:1", "16:9", "9:16", "4:3", "3:4"] = "16:9"
    reference_image_path: str = ""


class MediaTtsRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=4000)
    output_path: str = "assets/voiceover.wav"
    voice: str = Field("Kore", min_length=1, max_length=60)
    style: str = Field("clear, natural narration", max_length=200)


class MediaFfmpegRequest(BaseModel):
    operation: Literal["trim", "compress", "extract_audio", "burn_subtitles", "slideshow"]
    input_files: List[str] = Field(..., min_length=1, max_length=30)
    output_path: str = Field(..., min_length=1)
    options: Dict[str, Any] = Field(default_factory=dict)
    async_queue: bool = True


class WorkflowTemplateCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str = Field("", max_length=500)
    workflow_type: WorkflowTypeLiteral = "general"
    use_worktree: bool = False
    prompt_template: str = Field(..., min_length=1, max_length=6000)
    steps: List[str] = Field(default_factory=list)
    category: Literal["engineering", "research", "data", "media", "custom"] = "custom"

    @field_validator("name")
    @classmethod
    def _validate_name(cls, v: str) -> str:
        res = _require_non_blank(v)
        return res if res is not None else ""

    @field_validator("prompt_template")
    @classmethod
    def _validate_prompt_template(cls, v: str) -> str:
        res = _require_non_blank(v, strip=False)
        return res if res is not None else ""


class WorkflowTemplateUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    description: Optional[str] = None
    workflow_type: Optional[WorkflowTypeLiteral] = None
    use_worktree: Optional[bool] = None
    prompt_template: Optional[str] = Field(default=None, min_length=1, max_length=6000)
    steps: Optional[List[str]] = None
    category: Optional[Literal["engineering", "research", "data", "media", "custom"]] = None

    @field_validator("name")
    @classmethod
    def _validate_name(cls, v: Optional[str]) -> Optional[str]:
        return _require_non_blank(v)

    @field_validator("prompt_template")
    @classmethod
    def _validate_prompt_template(cls, v: Optional[str]) -> Optional[str]:
        return _require_non_blank(v, strip=False)


class WorkflowTemplateRunRequest(BaseModel):
    channel_id: str = "team-general"
    goal: str = Field(..., min_length=1, max_length=4000)
    context_note: str = Field("", max_length=2000)
    attachments: List[Dict[str, Any]] = Field(default_factory=list)


ReportPeriodLiteral = Literal["daily", "weekly", "monthly"]


class EtlRunRequest(BaseModel):
    raw_dir: str = Field("raw_data", min_length=1, max_length=200)
    warehouse_rel: str = Field("analytics/sales_warehouse.db", min_length=1, max_length=240)
    auto_seed: bool = True


class PeriodicReportRequest(BaseModel):
    period: ReportPeriodLiteral = "monthly"
    formats: List[Literal["md", "docx"]] = Field(default_factory=lambda: ["md", "docx"])
    warehouse_rel: str = Field("analytics/sales_warehouse.db", min_length=1, max_length=240)
    raw_dir: str = Field("raw_data", min_length=1, max_length=200)
    auto_etl: bool = True
    auto_seed: bool = True
    include_chart: bool = True


class ReportScheduleCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    period: ReportPeriodLiteral = "daily"
    run_hour: int = Field(8, ge=0, le=23)
    run_minute: int = Field(0, ge=0, le=59)
    day_of_week: int = Field(0, ge=0, le=6)
    day_of_month: int = Field(1, ge=1, le=28)
    formats: List[Literal["md", "docx"]] = Field(default_factory=lambda: ["md", "docx"])
    warehouse_rel: str = Field("analytics/sales_warehouse.db", min_length=1, max_length=240)
    raw_dir: str = Field("raw_data", min_length=1, max_length=200)
    auto_etl: bool = True
    enabled: bool = True

    @field_validator("name")
    @classmethod
    def _validate_sched_name(cls, v: str) -> str:
        res = _require_non_blank(v)
        return res if res is not None else ""


class ReportScheduleUpdate(BaseModel):
    name: Optional[str] = Field(default=None, min_length=1, max_length=120)
    period: Optional[ReportPeriodLiteral] = None
    run_hour: Optional[int] = Field(default=None, ge=0, le=23)
    run_minute: Optional[int] = Field(default=None, ge=0, le=59)
    day_of_week: Optional[int] = Field(default=None, ge=0, le=6)
    day_of_month: Optional[int] = Field(default=None, ge=1, le=28)
    formats: Optional[List[Literal["md", "docx"]]] = None
    auto_etl: Optional[bool] = None
    enabled: Optional[bool] = None

    @field_validator("name")
    @classmethod
    def _validate_sched_name_opt(cls, v: Optional[str]) -> Optional[str]:
        return _require_non_blank(v)
