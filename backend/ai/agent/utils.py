import yaml
import re

def load_yml(path: str):
    with open(path, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)
    return config

def load_json(path: str):
    with open(path, "r", encoding="utf-8") as f:
        data = f.read()
    return data

def _norm(t: str) -> str:
    return re.sub(r"[\W_]+", " ", t.lower()).strip()


def _evidence_ok(evidence: str, source: str) -> bool:
    n = _norm(evidence)
    return len(n) >= 8 and n in _norm(source)      # câu trích phải thật sự nằm trong văn bản gốc


def _has_skill(skill: str, my_skills: set[str], cv_lower: str) -> bool:
    s = skill.lower().strip()
    if s in my_skills:
        return True
    return re.search(rf"(?<!\w){re.escape(s)}(?!\w)", cv_lower) is not None   # CV có nhắc trong văn bản

def _skill_names(v) -> list[str]:
    out = []
    for x in v or []:
        if isinstance(x, str):
            name = x
        elif isinstance(x, dict):
            name = x.get("name_skill") or x.get("name") or ""
        else:
            name = ""
        if name.strip():
            out.append(name.strip())
    return out