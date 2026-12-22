from pydantic import BaseModel, BeforeValidator, Field, field_validator
from typing import Optional, Annotated, Literal, TypedDict
import operator

from enum import Enum

import re

# ---------------------------------------------------------------------------
# CV Structure (Profile)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Shared sanitizers
# ---------------------------------------------------------------------------
_JUNK_VALUES = {
    "n/a", "null", "none", "unknown", "",
    "-", "--", "không", "không có", "chưa có", "khong", "khong co",   # [MỚI] giá trị rác tiếng Việt
}


def sanitize_str(v) -> Optional[str]:
    """Strip whitespace and normalize junk values ("N/A", "null"...) to None.
    Only touches strings; anything else (list, dict, etc.) is left alone so it
    doesn't get silently wiped by a validator meant for scalar strings."""
    if v is None:
        return None
    if isinstance(v, str):
        cleaned = v.strip()
        return None if cleaned.lower() in _JUNK_VALUES else cleaned
    return v


def sanitize_str_list(v) -> list[str]:
    """Strip + drop empty/junk entries from a list of strings."""
    # [SỬA] LLM đôi khi trả một chuỗi thay vì list -> tách ra thay vì bỏ mất dữ liệu
    if isinstance(v, str):
        v = re.split(r"[\n,;]", v)
    if not isinstance(v, list):
        return []
    result = []
    for item in v:
        if isinstance(item, str):
            cleaned = item.strip()
            if cleaned and cleaned.lower() not in _JUNK_VALUES:
                result.append(cleaned)
    return result


CleanText = Annotated[Optional[str], BeforeValidator(sanitize_str)]
CleanTextList = Annotated[list[str], BeforeValidator(sanitize_str_list)]


# ---------------------------------------------------------------------------
# [MỚI] Vai trò: dùng CHUNG cho CV và JD để so khớp trực tiếp
# ---------------------------------------------------------------------------
RoleType = Literal[
    "ai_application",    # xây ứng dụng / agent / RAG trên model có sẵn
    "ml_research",       # nghiên cứu, huấn luyện model
    "ml_infra",          # serving, inference, MLOps, hạ tầng
    "data_science",      # phân tích, thống kê, mô hình dự đoán
    "data_engineering",
    "backend",
    "other",
]


# ---------------------------------------------------------------------------
# Professional summary
# ---------------------------------------------------------------------------
class Summarize(BaseModel):
    summary_text: CleanText = Field(
        default=None,
        description="The information describing personal passion / professional summary as stated in the resume"
    )
    target_role: CleanText = Field(
        default=None,
        description="The target role explicitly mentioned by the candidate"
    )
    year_mentioned: CleanText = Field(
        default=None,
        description="The years of experience explicitly mentioned by the candidate in the summary"
    )

    @field_validator("year_mentioned", mode="after")
    @classmethod
    def validate_year_format(cls, value: Optional[str]) -> Optional[str]:
        # A "years mentioned" string with no digit at all is not usable data.
        if value is None:
            return None
        return value if any(ch.isdigit() for ch in value) else None


# ---------------------------------------------------------------------------
# Skills
# ---------------------------------------------------------------------------
class SkillType(str, Enum):
    hard = "hard_skill"
    soft = "soft_skill"


class Skill(BaseModel):
    name_skill: str = Field(description="Name of the skill, as written in the resume")
    type_of_skill: SkillType = Field(description="hard_skill or soft_skill")
    contextualized_skills_text: str = Field(
        description=(
            "Write a cohesive 3-4 sentence paragraph synthesizing the candidate's technical stack "
            "in the context of their overall seniority, domain expertise, and real-world usage. "
            "Explicitly connect specific tools/frameworks to how they were applied across their work experience and projects "
            "(e.g., backend serving, LLM agent orchestration, RAG pipelines, MLOps). "
            "Use standard industry terminology without fabricating unmentioned skills."
        )
    )

    @field_validator("name_skill", mode="before")
    @classmethod
    def validate_name_skill(cls, value: str) -> str:
        # A Skill entry only exists if the model chose to extract it, so the
        # name itself must not be empty — unlike optional descriptive fields
        # elsewhere, there's no legitimate case for a nameless skill.
        if not isinstance(value, str) or value.strip() == "":
            raise ValueError("name_skill must not be empty — drop this entry instead of leaving it blank.")
        return value.strip()


# ---------------------------------------------------------------------------
# Education
# ---------------------------------------------------------------------------
class EducationItem(BaseModel):
    institution: str = Field(description="Tên trường / Học viện")
    degree: CleanText = Field(default=None, description="Bằng cấp / Ngành học")
    location: CleanText = Field(default=None, description="Địa điểm (thành phố, quốc gia)")
    period: CleanText = Field(default=None, description="Khoảng thời gian học (ví dụ: 2020 - 2024)")
    coursework: CleanText = Field(default=None, description="Môn học tiêu biểu / Đề tài")
    gpa: CleanText = Field(default=None, description="Điểm trung bình tích lũy")
    contextualized_education_text: str = Field(
        description=(
            "Write a 2-3 sentence summary of the candidate's academic background, including degree, major, institution, "
            "graduation status, relevant specialized coursework (e.g., Machine Learning, NLP, Computer Vision), "
            "and notable academic honors, research awards, or language certifications."
        )
    )

    @field_validator("institution", mode="before")
    @classmethod
    def validate_institution(cls, value: str) -> str:
        # institution is the anchor field for an education entry to exist at
        # all; degree/location/etc. stay optional since CVs frequently omit them.
        if not isinstance(value, str) or value.strip() == "":
            raise ValueError("institution must not be empty — drop this entry instead of leaving it blank.")
        return value.strip()


# ---------------------------------------------------------------------------
# Work experience
# ---------------------------------------------------------------------------
class WorkExperienceItem(BaseModel):
    company: str = Field(description="Name of company")
    title: CleanText = Field(default=None, description="Title/role at the company")
    location: CleanText = Field(default=None, description="Location of the company")
    technologies: CleanTextList = Field(
        default_factory=list,
        description="List of technologies used"
    )
    period: CleanText = Field(
        default=None,
        description="Period worked at the company, formatted as 'YYYY-MM - YYYY-MM' or 'YYYY-MM - present'",
    )
    # [SỬA] trước đây default_factory=None khiến trường bị bắt buộc
    achievements: CleanTextList = Field(
        default_factory=list,
        description="Bullet-point achievements/responsibilities, extracted verbatim",
    )
    contextualized_experience_text:str = Field(
        description=(
            "Write a cohesive 4-5 sentence summary of the candidate's professional work history, "
            "highlighting their job titles, tenure, engineering ownership, system architectures built, "
            "and measurable business or technical impact. Frame their responsibilities in terms of production readiness, "
            "collaboration, and problem-solving capabilities relevant to target job descriptions."
        )
    )

    @field_validator("company", mode="before")
    @classmethod
    def validate_company(cls, value: str) -> str:
        if not isinstance(value, str) or value.strip() == "":
            raise ValueError("company must not be empty — drop this entry instead of leaving it blank.")
        return value.strip()


# ---------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------
class ProjectItem(BaseModel):
    name: str = Field(description="Name of project")
    technologies: CleanTextList = Field(default_factory=list, description="List of technologies used")
    period: CleanText = Field(default=None, description="Time period working on this project")
    descriptions: CleanTextList = Field(default_factory=list, description="Descriptions of the project, verbatim")
    contextualized_project_text: str = Field(
        description=(
            "Write a cohesive 4-5 sentence overview of the candidate's key technical and personal projects. "
            "For each major project, connect the problem statement, architectural design, core algorithms or AI techniques used, "
            "and end-to-end deployment or evaluation outcomes. Emphasize hands-on engineering depth and practical implementation."
        )
    )

    @field_validator("name", mode="before")
    @classmethod
    def validate_name(cls, value: str) -> str:
        if not isinstance(value, str) or value.strip() == "":
            raise ValueError("name must not be empty — drop this entry instead of leaving it blank.")
        return value.strip()


# ---------------------------------------------------------------------------
# Top-level CV response
# ---------------------------------------------------------------------------
class ValidationStatus(str, Enum):
    valid = "valid"          # looks like a genuine, reasonably complete resume
    partial = "partial"      # some resume-like content but sparse/incomplete
    invalid = "invalid"      # not a resume (spam, random text, injection-only)


class SchemaCVResponse(BaseModel):
    professional_summary: Summarize = Field(default_factory=Summarize)
    # [MỚI] vai trò công việc gần đây nhất của ứng viên
    role_type: Optional[RoleType] = Field(
        default=None,
        description=(
            "Main nature of the candidate's most recent work (last 1-2 roles and projects). "
            "Decide from what they actually did, not from buzzwords. null if unclear."
        ),
    )
    total_exp_years: float = Field(default=0.0, ge=0.0, description="Total years of experience")
    skills: list[Skill] = Field(default_factory=list)
    education: list[EducationItem] = Field(default_factory=list)
    work_experience: list[WorkExperienceItem] = Field(default_factory=list)
    projects: list[ProjectItem] = Field(default_factory=list)
    additional_info: CleanTextList = Field(default_factory=list)
    validation_status: ValidationStatus = Field(default=ValidationStatus.invalid)

    @field_validator("total_exp_years", mode="after")
    @classmethod
    def round_exp_years(cls, value: float) -> float:
        return round(value, 1)


# ---------------------------------------------------------------------------
# JD Structure (Job)
# ---------------------------------------------------------------------------
class LLMJDSchema(BaseModel):
    # [MỚI]
    title: CleanText = Field(default=None, description="Job title exactly as written in the job description")

    # [MỚI]
    role_type: Optional[RoleType] = Field(
        default=None,
        description=(
            "Main nature of the work, decided from the responsibilities, NOT from buzzwords in the title. "
            "Example: building apps/agents on existing models = ai_application; "
            "optimizing inference/serving = ml_infra. null if unclear."
        ),
    )

    # [SỬA] chỉ kỹ năng bắt buộc
    must_have_skills: CleanTextList = Field(
        default_factory=list,
        description=(
            "Technical skills explicitly REQUIRED (marked must / required / yêu cầu / bắt buộc). "
            "One skill per item. Exclude skills marked as a plus."
        ),
    )

    # [MỚI]
    nice_to_have_skills: CleanTextList = Field(
        default_factory=list,
        description="Technical skills marked as a plus / preferred / nice to have / ưu tiên / là lợi thế",
    )

    # [SỬA] Optional: phân biệt "không nêu" với "yêu cầu 0 năm"
    min_exp_years: Optional[float] = Field(
        default=None, ge=0.0,
        description="Minimum years of experience explicitly required. null if the JD does not state it (do NOT use 0)",
    )

    responsibilities: CleanText = Field(
        default=None,
        description="The responsibilities as stated in the job description, one per line"
    )

    requirements: CleanText = Field(
        default=None,
        description="The requirements as stated in the job description, one per line"
    )

    required_years: Optional[float] = Field(
        None, description="Minimum years of experience stated in the JD. Null if not stated."
    )

    @field_validator("responsibilities", "requirements", mode="before")
    @classmethod
    def join_list_to_text(cls, value) -> str | None:
        if isinstance(value, list):
            return "\n".join(str(v).strip() for v in value if str(v).strip())
        return value

    @field_validator("min_exp_years", mode="after")
    @classmethod
    def round_exp_years(cls, value: Optional[float]) -> Optional[float]:
        return None if value is None else round(value, 1)

# ---------------------------------------------------------------------------
# RUBRIC
# ---------------------------------------------------------------------------
class Criterion(BaseModel):
    score: int = Field(ge = 0, le = 10)
    cv_evidence: str = Field(description="Trích NGUYÊN VĂN một câu trong CV; để rỗng nếu không có")
    jd_evidence: str = Field(description="Trích NGUYÊN VĂN một câu trong JD; để rỗng nếu không có")
    reason: str = Field(description="1 câu giải thích điểm")

class RubricJudgement(BaseModel):
    experience_relevance: Criterion
    domain_fit: Criterion

# ---------------------------------------------------------------------------
# FEEDBACK
# ---------------------------------------------------------------------------

class GapAdvice(BaseModel):
    topic: str
    kind: Literal["missing_skill", "unclear_in_cv"]
    advice: str = Field(description="Tiếng Việt có dấu, 1-2 câu, hành động cụ thể")

class FeedbackResult(BaseModel):
    summary: str = Field(description="2-3 câu tiếng Việt về mức độ phù hợp tổng thể")
    strengths: list[str]
    gaps: list[GapAdvice]

# ---------------------------------------------------------------------------
# Graph
# ---------------------------------------------------------------------------
class JobTitle(BaseModel):
    title: str = Field(
        min_length=2,
        description="Job title chuẩn thị trường, dùng để search trên trang tuyển dụng. "
                    "Không kèm tên công ty, địa điểm hay cấp bậc.",
    )
    reason: str = Field(
        description="1-2 câu cho người dùng: vì sao title này hợp, dẫn từ skill/dự án/kinh nghiệm "
                    "có thật trong CV. Không bịa.",
    )

class TitleSuggestions(BaseModel):
    titles: list[JobTitle] = Field(min_length=5, max_length=5)

def merge_jobs(left, right):
    """Gộp JD từ các nhánh song song, bỏ trùng theo job_id."""
    merged = {j["job_id"]: j for j in (left or [])}
    merged.update({j["job_id"]: j for j in (right or [])})
    return list(merged.values())


def merge_dict(left, right):
    """Gộp kết quả các nhánh song song theo khóa (title)."""
    return {**(left or {}), **(right or {})}

class DiscoveryState(TypedDict, total=False):
    # input
    user_id: str
    cv_file_key: str
    # CV / profile
    cv_hash: str
    cv_changed: bool
    cv_text: str
    profile: dict
    profile_version: int
    # titles
    suggested_titles: list[dict]
    target_titles: list[str]
    # scrape
    jobs: Annotated[list[dict], merge_jobs] 
    jds: Annotated[list[dict], merge_jobs]       # <-- thêm mới
    # kết quả
    title_results: Annotated[dict, merge_dict]       # <-- thêm reducer
    score: Annotated[dict, merge_jobs]
    ranked: list[dict]

    rubric: Annotated[list[dict], merge_jobs]
    final: list[dict]
    feedback: dict
    # điều khiển
    revision_count: int
    status: str