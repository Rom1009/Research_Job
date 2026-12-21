from FlagEmbedding import BGEM3FlagModel
from typing import Any, Iterable
from .schema import SchemaCVResponse , LLMJDSchema

# ---------------------------------------------------------------------------
# Normal skills
# ---------------------------------------------------------------------------

SKILL_ALIASES = {
    "postgres": "postgresql",
    "js": "javascript",
    "ts": "typescript",
    "reactjs": "react",
    "react.js": "react",
    "nodejs": "node.js",
    "k8s": "kubernetes",
}
def normalize_skill(name: str) -> str:
    key = " ".join(name.lower().split())
    return SKILL_ALIASES.get(key, key)


def normalize_skills(names: Iterable[str | None] | None) -> list[str]:
    normalized = (normalize_skill(n) for n in names or [] if n)
    # dict.fromkeys: loại trùng mà vẫn giữ thứ tự
    return list(dict.fromkeys(n for n in normalized if n))

def join_present(*values: object, sep: str = " ") -> str:
    cleaned = (str(v).strip() for v in values if v is not None)
    return sep.join(v for v in cleaned if v)

def _role_to_str(role) -> str:
    if not role:
        return ""
    return str(getattr(role, "value", role))

# ---------------------------------------------------------------------------
# Profile divide into sparse and dense
# ---------------------------------------------------------------------------

def cv_to_sparse_query(cv: SchemaCVResponse) -> str:
    role = _role_to_str(cv.role_type)
    experiences = cv.work_experience or []
    projects = cv.projects or []

    skills = normalize_skills(s.name_skill for s in cv.skills or [])
    techs = normalize_skills(
        t for item in [*experiences, *projects] for t in item.technologies or []
    )
    extra_techs = [t for t in techs if t not in skills]
    titles = [join_present(e.title) for e in experiences]

    # role và skills lặp 2 lần để giữ trọng số như bản cũ của bạn
    return join_present(
        role, role,
        *skills, *skills,
        *titles,
        *extra_techs,
    )


def cv_to_dense_query(cv: SchemaCVResponse) -> str:
    summary = cv.professional_summary
    skills = normalize_skills(s.name_skill for s in cv.skills or [])

    experience = join_present(
        *(
            join_present(e.title, e.achievements, sep=": ")
            for e in cv.work_experience or []
        ),
        sep=" | ",
    )
    projects = join_present(
        *(
            join_present(p.name, p.descriptions, sep=": ")
            for p in cv.projects or []
        ),
        sep=" | ",
    )
    education = join_present(
        *(join_present(e.degree) for e in cv.education or []),
        sep=", ",
    )

    fields = [
        ("Target Role", _role_to_str(cv.role_type)),
        ("Summary", join_present(summary) if summary else ""),
        ("Core Skills", ", ".join(skills)),
        ("Work Experience", experience),
        ("Projects", projects),
        ("Education", education),
    ]
    return "\n".join(f"{label}: {text}" for label, text in fields if text)


# ---------------------------------------------------------------------------
# JD divide into sparse and dense
# ---------------------------------------------------------------------------


def jd_to_sparse_doc(jd: LLMJDSchema) -> str:
    parts: list[str] = []

    if jd.title:
        parts.extend([jd.title, jd.title])

    role_str = _role_to_str(jd.role_type)
    if role_str:
        parts.extend([role_str, role_str])

    if jd.must_have_skills:
        must_str = " ".join(jd.must_have_skills)
        parts.extend([must_str, must_str])

    if jd.nice_to_have_skills:
        parts.append(" ".join(jd.nice_to_have_skills))

    if jd.requirements:
        parts.append(jd.requirements)

    return " ".join(p.strip() for p in parts if p and p.strip())

def jd_to_dense_doc(jd: LLMJDSchema) -> str:
    sections: list[str] = []

    role_str = _role_to_str(jd.role_type)
    if jd.title and role_str:
        sections.append(f"Job Title: {jd.title} ({role_str}).")
    elif jd.title:
        sections.append(f"Job Title: {jd.title}.")
    elif role_str:
        sections.append(f"Role Category: {role_str}.")

    if jd.must_have_skills:
        sections.append(f"Required Skills: {', '.join(jd.must_have_skills)}.")
    if jd.nice_to_have_skills:
        sections.append(f"Preferred Skills: {', '.join(jd.nice_to_have_skills)}.")

    # 3. Trách nhiệm & yêu cầu công việc (giữ ngữ cảnh hành động)
    if jd.responsibilities:
        resp_clean = " ".join(line.strip() for line in jd.responsibilities.splitlines() if line.strip())
        sections.append(f"Responsibilities: {resp_clean}")

    if jd.requirements:
        req_clean = " ".join(line.strip() for line in jd.requirements.splitlines() if line.strip())
        sections.append(f"Requirements: {req_clean}")

    return "\n".join(sections).strip()

# ---------------------------------------------------------------------------
# Embedding
# ---------------------------------------------------------------------------

class BGEM3Encoder:
    def __init__(self, model: str = "BAAI/bge-m3", use_fp16: bool = True):
        self.model = BGEM3FlagModel(model, use_fp16=use_fp16)

    def encode(self, texts: list[str]) -> dict[str, Any]:
        output = self.model.encode(
            texts, 
            return_dense = True,
            return_sparse = True,
            return_colbert_vecs = False,
        )
        return {
            "dense": output["dense_vecs"],
            "sparse": output["lexical_weights"]
        }