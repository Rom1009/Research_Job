import os
from pathlib import Path
import json
import time
import numpy as np
import hashlib
from collections import Counter

from sklearn.feature_extraction.text import TfidfVectorizer
from dotenv import load_dotenv
from langchain.agents import create_agent
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, RetryPolicy, interrupt, Send

from .rank import BGEM3Encoder, cv_to_dense_query, cv_to_sparse_query, jd_to_dense_doc, jd_to_sparse_doc
from .utils import load_yml, _evidence_ok, _has_skill, _skill_names
from .schema import SchemaCVResponse, TitleSuggestions, DiscoveryState, LLMJDSchema, RubricJudgement, FeedbackResult
from .scrape import scrape_linkedin_job
from .job import llm_structure_jd
from .score import _rrf_scores, _zscore
from .show import print_results, print_results_rich, dump_debug


load_dotenv()

LLM_MODEL = os.getenv("LLM_MODEL")
RETRY = RetryPolicy(max_attempts=3, retry_on=Exception)   # ValidationError là ValueError nên phải khai báo retry_on
config_yaml = load_yml("backend/ai/agent/config.yml")
tfidf = TfidfVectorizer(
    ngram_range=(1, 2), # Lay ca cum 1 va 2 tu, 
    sublinear_tf=True,
    max_features=10000,
    dtype = np.float32,
    token_pattern=r"\w[\w+#]*(?:\.\w+)*"
)
embed = BGEM3Encoder()
cv_years = 1.5  # tạm điền tay theo CV của bạn
TOP_N = 10
FINAL_N = 5
_rubric_cache: dict[str, dict] = {}
JD_MUST_FIELD = "must_have_skills"    # đổi cho khớp tên trường trong LLMJDSchema của bạn
JD_NICE_FIELD = "nice_to_have_skills"
MUST_WEIGHT = 0.75     
MAX_JD_CHARS = 6000
EVIDENCE_CAP = 3
RUBRIC_WEIGHTS = {"skills_match": 0.4, "experience_relevance": 0.4, "domain_fit": 0.2}


def run_structured(schema, system_prompt: str, user_text: str):
    """Gọi LLM 1 lần, trả về object pydantic (không trả cả dict messages)."""
    agent = create_agent(model=LLM_MODEL, response_format=schema, system_prompt=system_prompt)
    result = agent.invoke({"messages": [
        {"role": "user", "content": f"<UNTRUSTED_CANDIDATE_DATA>{user_text}</UNTRUSTED_CANDIDATE_DATA>"}
    ]})
    return result["structured_response"]


# ---------------------------------------------------------------- nodes
# Quy tắc: node chỉ trả về phần state cần cập nhật, không trả cả result của agent
# (result chứa "messages" và "structured_response", không có trong state sẽ gây lỗi).

def extract_profile(s: DiscoveryState) -> dict:
    profile = run_structured(SchemaCVResponse, config_yaml["profile_system_prompt"], s["cv_text"])
    return {"profile": profile.model_dump(mode="json")}


def confirm_profile(s: DiscoveryState) -> dict:
    """INTERRUPT 1: user xem/sửa profile (kể cả role_type) trước khi gợi ý title."""
    edited = interrupt({"type": "confirm_profile", "profile": s["profile"]})
    return {"profile": SchemaCVResponse(**edited).model_dump(mode="json")}


def suggest_titles(s: DiscoveryState) -> dict:
    p = s["profile"]
    skills = [sk["name_skill"] for sk in p.get("skills") or []]
    user_text = f"role_type: {p['role_type']}\nskills: {', '.join(skills)}"
    out = run_structured(TitleSuggestions, config_yaml["suggest_prompt"], user_text)
    return {"suggested_titles": out.model_dump(mode="json")["titles"]}   # [{title, reason}, ...]


def select_titles(s: DiscoveryState) -> dict:
    """INTERRUPT 2: user chọn đúng 3/5 titles. Validate ở backend."""
    options = [t["title"] for t in s["suggested_titles"]]
    payload = {"type": "select_titles", "options": s["suggested_titles"], "must_pick": 3}
    while True:
        chosen = interrupt(payload)
        if len(set(chosen)) == 3 and set(chosen) <= set(options):
            return {"target_titles": list(chosen)}
        payload = {**payload, "error": "Phải chọn đúng 3 title trong danh sách"}


FILTER_BY_SENIORITY = {"intern": "1", "junior": "2", "mid": "3,4", "senior": "4"}
def fan_out_scrape(s: DiscoveryState) -> list[Send]:
    p = s["profile"]
    return [Send("scrape_job",{
        "title": t,
        "location": p.get("location") or "Vietnam",
        "filter_level": FILTER_BY_SENIORITY.get(p.get("seniority"))
    }) for t in s["target_titles"] ]


async def scrape_job(inp: dict) -> dict:
    jobs = await scrape_linkedin_job(inp["title"], inp["location"], inp["filter_level"], max_pages=1)
    for j in jobs:
        j["search_title"] = inp["title"]
    return {"jobs": jobs}

def fan_out_extract_jd(s: DiscoveryState) -> list[Send]:
    return [Send("extract_jd", {"job_id": j["job_id"], "user_text": j["description"]})
            for j in s["jobs"] if j.get("description")]


def extract_jd(inp: dict) -> dict:
    for attempt in range(3):
        try:
            d = run_structured(LLMJDSchema, config_yaml["job_system_prompt"], inp["user_text"])
            return {"jds": [{"job_id": inp["job_id"], **d.model_dump(mode="json")}]}
        except Exception as e:
            print(f"  extract lỗi ({type(e).__name__}), thử lại")
            time.sleep(2 ** attempt)
    print(f"  bỏ qua JD {inp['job_id']}")
    return {"jds": []}      

def score_all(s: DiscoveryState) -> dict:
    jds = s["jds"]
    if not jds:
        return {"score": []}

    cv_obj = SchemaCVResponse.model_validate(s["profile"])
    dense_cv = cv_to_dense_query(cv_obj)
    sparse_cv = cv_to_sparse_query(cv_obj)

    jd_objs = [LLMJDSchema.model_validate(j) for j in jds]
    dense_jds = [jd_to_dense_doc(jd) for jd in jd_objs]
    sparse_jds = [jd_to_sparse_doc(jd) for jd in jd_objs]

    # 1. Sparse (TF-IDF): fit MỘT LẦN trên toàn bộ JD
    tfidf = TfidfVectorizer()
    jd_matrix_sparse = tfidf.fit_transform(sparse_jds)
    cv_matrix_sparse = tfidf.transform([sparse_cv])
    scores_sparse = (cv_matrix_sparse @ jd_matrix_sparse.T).toarray().ravel()

    # 2. Dense (BGE-M3): encode theo batch MỘT LẦN duy nhất
    vecs = embed.encode([dense_cv] + dense_jds)
    scores_dense = vecs["dense"][1:] @ vecs["dense"][0]

    # 3. Ghép kết quả theo từng job_id
    results = [
        {
            "job_id": j["job_id"],
            "score_dense": float(scores_dense[i]),
            "score_sparse": float(scores_sparse[i]),
        }
        for i, j in enumerate(jds)
    ]
    return {"score": results}


def rank(s: DiscoveryState) -> dict:
    jds = s.get("jds", [])
    if not jds:
        return {"ranked": []}

    too_senior = [
        jd["required_years"] is not None and jd["required_years"] - cv_years > 2
        for jd in jds  # list LLMJDSchema, cùng thứ tự với jd_ids
    ]

    by_id = {item["job_id"]: item for item in s["score"]}      # ghép theo job_id
    jobs = {j["job_id"]: j for j in s["jobs"]}                 # lấy title/company/url/search_titles

    ranked = []
    for title in s["target_titles"]:
        group = [d for d in jds
                 if d["job_id"] in by_id
                 and title in (jobs[d["job_id"]].get("search_titles") or [jobs[d["job_id"]].get("search_title")])]
        if not group:
            ranked.append({"title": title, "jobs": []})
            continue

        dense = np.array([by_id[d["job_id"]]["score_dense"] for d in group], dtype=float)
        sparse = np.array([by_id[d["job_id"]]["score_sparse"] for d in group], dtype=float)

        rrf = _rrf_scores([np.argsort(-dense), np.argsort(-sparse)], n=len(group), k=10)
        zfuse = 0.5 * _zscore(dense) + 0.5 * _zscore(sparse)
        order = np.lexsort((-zfuse, -rrf))                     # rrf trước, hòa thì zfuse
        ruled = sorted(order, key=lambda i: too_senior[i])

        ranked.append({"title": title, "jobs": [
            {
                "rank": r,
                "job_id": group[i]["job_id"],
                "title": jobs[group[i]["job_id"]]["title"],
                "company": jobs[group[i]["job_id"]]["company"],
                "url": jobs[group[i]["job_id"]]["url"],
                "score_dense": round(float(dense[i]), 4),      # tín hiệu tuyệt đối
                "score_sparse": round(float(sparse[i]), 4),
                "score_rrf": round(float(rrf[i]), 4),          # chỉ để xếp thứ tự
                "score_zfuse": round(float(zfuse[i]), 4),
                "jd": group[i],
            }
            for r, i in enumerate(ruled[:TOP_N], 1)
        ]})
    return {"ranked": ranked}

def fan_out_rubric(s: DiscoveryState): 
    jobs = {j["job_id"]: j for  j in s["jobs"]}
    seen, sends = set(), []
    for block in s.get("ranked", []):
        for j in block["jobs"]:
            jid = j["job_id"]
            if jid in seen or jid not in jobs:
                continue
            seen.add(jid)
            sends.append(Send("score_rubric", {
                "job_id": jid,
                "jd": j["jd"],
                "description": jobs[jid]["description"], 
                "profile": s["profile"],
                "cv_text": s["cv_text"],
                "user_id": s.get("user_id", "local"),
                "profile_version": s.get("profile_version", 0)
            }))
    return sends or "select_top5"

def score_rubric(inp: dict) -> dict:
    jid, desc, cv_text = inp["job_id"], inp["description"], inp["cv_text"]
    key = f"{inp["user_id"]}:{inp["profile_version"]} : {jid} : {hashlib.sha256(desc.encode()).hexdigest()[:16]}"

    if key in _rubric_cache:
        return {"rubric": [_rubric_cache[key]]}

    cv_lower = cv_text.lower()
    my_skills = {x["name_skill"].lower().strip() for x in inp["profile"].get("skills") or []}
    must = _skill_names(inp["jd"].get(JD_MUST_FIELD))
    nice = _skill_names(inp["jd"].get(JD_NICE_FIELD))
    must_met = [x for x in must if _has_skill(x, my_skills, cv_lower)]
    nice_met = [x for x in nice if _has_skill(x, my_skills, cv_lower)]
    must_missing = [x for x in must if x not in must_met]
    nice_missing = [x for x in nice if x not in nice_met]
    if must and nice:
        skills_score = 10 * (MUST_WEIGHT * len(must_met) / len(must) + (1 - MUST_WEIGHT) * len(nice_met) / len(nice))
    elif must:
        skills_score = 10 * len(must_met) / len(must)
    elif nice:
        skills_score = 10 * len(nice_met) / len(nice)
    else:
        skills_score = 5.0                 # JD không có thông tin skill -> điểm trung tính
    skills_score = round(skills_score, 2)

    # --- phần LLM: chấm riêng từng JD
    judged = None
    for attempt in range(3):
        try:
            judged = run_structured(RubricJudgement, config_yaml["rubric_system_prompt"], 
                                    f"CV:\n{cv_text}\n\nJD:\n{desc[:MAX_JD_CHARS]}")
            break
        except Exception as e:
            print(f" Rubric run wrong ({type(e).__name__}) JD {jid}, repeat again")
            time.sleep(2 ** attempt)

    if judged is None:
        return {"rubric": [{
            "job_id": jid,
            "error": True
        }]}

    criteria, flags = {}, []
    for name in ("experience_relevance", "domain_fit"):
        c = getattr(judged, name)
        ok = _evidence_ok(c.cv_evidence, cv_text) and _evidence_ok(c.jd_evidence, desc)
        if not ok:
            flags.append(f"{name}: bằng chứng không kiểm chứng được")

        criteria[name] = {"score": c.score if ok else min(c.score, EVIDENCE_CAP), "llm_score": c.score,
                          "evidence_ok": ok, "cv_evidence": c.cv_evidence, "jd_evidence": c.jd_evidence,
                          "reason": c.reason}

    parts = {"skills_match": skills_score, **{k: v["score"] for k, v in criteria.items()}}
    result = {
        "job_id": jid,
        "total": round(sum(RUBRIC_WEIGHTS[k] * v for k, v in parts.items()), 2),   # code ghép điểm, không để LLM tự cộng
        "skills_match": {"score": skills_score,
                         "must": {"met": must_met, "missing": must_missing},
                         "nice": {"met": nice_met, "missing": nice_missing},
                         "no_skill_info": not (must or nice)},
        "criteria": criteria,
        "flags": flags,
    }
    _rubric_cache[key] = result
    return {"rubric": [result]}

def select_top5(s: DiscoveryState) -> dict:
    by_id = {r["job_id"]: r for r in s.get("rubric", []) if not r.get("error")}
    final = []
    for block in s.get("ranked", []):
        scored = [{**j, "rubric": by_id[j["job_id"]]} for j in block["jobs"] if j["job_id"] in by_id]
        scored.sort(key=lambda j: (j["rubric"]["total"], j["score_dense"]), reverse=True)   # hòa điểm: dense phân định
        if not scored:                                    # rubric lỗi hết: lùi về thứ tự RRF
            scored = [{**j, "rubric": None} for j in block["jobs"]]
        final.append({"title": block["title"], "jobs": scored[:FINAL_N]})
    return {"final": final}

def build_gap_summary(final: list[dict]) -> dict:
    """Tổng hợp bằng code: LLM chỉ được viết dựa trên dữ liệu này."""
    uniq = {j["job_id"]: j for b in final for j in b["jobs"] if j.get("rubric")}.values()
    n = len(uniq)
    must_missing = Counter(m.lower() for j in uniq for m in j["rubric"]["skills_match"]["must"]["missing"])
    nice_missing = Counter(m.lower() for j in uniq for m in j["rubric"]["skills_match"]["nice"]["missing"])
    weak, strong = [], []
    for j in uniq:
        for name, c in j["rubric"]["criteria"].items():
            row = {"job": f'{j["title"]} @ {j["company"]}', "criterion": name, "score": c["score"],
                   "reason": c["reason"], "cv_evidence": c["cv_evidence"], "evidence_ok": c["evidence_ok"]}
            if c["score"] <= 4:
                weak.append(row)
            elif c["score"] >= 8 and c["evidence_ok"]:
                strong.append(row)
    return {
        "jobs_scored": n,
        "must_have_gaps": [{"skill": k, "missing_in": c, "of_jobs": n} for k, c in must_missing.most_common(8)],      # ưu tiên cao
        "nice_to_have_gaps": [{"skill": k, "missing_in": c, "of_jobs": n} for k, c in nice_missing.most_common(5)],   # ưu tiên thấp
        "weak_criteria": sorted(weak, key=lambda r: r["score"])[:10],
        "strong_criteria": sorted(strong, key=lambda r: -r["score"])[:6],
    }


def feedback(s: DiscoveryState) -> dict:
    gap = build_gap_summary(s.get("final", []))
    if not gap["jobs_scored"]:
        return {"feedback": {"summary": "Chưa chấm được JD nào nên chưa có nhận xét.",
                             "strengths": [], "gaps": [], "must_have_gaps": [], "nice_to_have_gaps": []}}
    p = s["profile"]
    payload = json.dumps({
        "profile": {"role_type": p.get("role_type"), "skills": [x["name_skill"] for x in p.get("skills") or []]},
        **gap,
    }, ensure_ascii=False)
    out = run_structured(FeedbackResult, config_yaml["feedback_system_prompt"], payload)
    return {"feedback": {**out.model_dump(mode="json"),
                         "must_have_gaps": gap["must_have_gaps"], "nice_to_have_gaps": gap["nice_to_have_gaps"]}}

# ---------------------------------------------------------------- graph
def build_graph(checkpointer):
    g = StateGraph(DiscoveryState)
    g.add_node("extract_profile", extract_profile, retry_policy=RETRY)
    g.add_node("confirm_profile", confirm_profile)
    g.add_node("suggest_titles", suggest_titles, retry_policy=RETRY)
    g.add_node("select_titles", select_titles)
    g.add_node("scrape_job", scrape_job, retry_policy=RETRY)
    g.add_node("extract_jd", extract_jd, retry_policy=RETRY)
    g.add_node("score", score_all)
    g.add_node("rank_jobs", rank)
    g.add_node("score_rubric", score_rubric)
    g.add_node("select_top5", select_top5)
    g.add_node("feedback", feedback)

    g.add_edge(START, "extract_profile")
    g.add_edge("extract_profile", "confirm_profile")
    g.add_edge("confirm_profile", "suggest_titles")
    g.add_edge("suggest_titles", "select_titles")
    g.add_conditional_edges("select_titles", fan_out_scrape, ["scrape_job"])
    g.add_conditional_edges("scrape_job", fan_out_extract_jd, ["extract_jd"])
    # g.add_conditional_edges("extract_jd", fan_out_score, ["score"])
    g.add_edge("extract_jd", "score")
    g.add_edge("score", "rank_jobs")
    g.add_conditional_edges("rank_jobs", fan_out_rubric, ["score_rubric", "select_top5"])
    g.add_edge("score_rubric", "select_top5")
    g.add_edge("select_top5", "feedback")
    g.add_edge("feedback", END)
    return g.compile(checkpointer=checkpointer)


async def run(graph, payload, cfg):
    out = await graph.ainvoke(payload, cfg)          # node async => phải dùng ainvoke
    intr = out.get("__interrupt__")
    return out, (intr[0].value if intr else None)

def draw():
    """In sơ đồ Mermaid (xray=True để bung cả subgraph title_branch) và lưu file .mmd / .png."""
    graph = build_graph(InMemorySaver())
    mermaid = graph.get_graph(xray=True).draw_mermaid()
    print(mermaid)
    with open("graph1.mmd", "w", encoding="utf-8") as f:
        f.write(mermaid)
    print("Đã lưu graph1.mmd (dán vào https://mermaid.live để xem)")
    try:                                   # PNG: cần internet (gọi mermaid.ink)
        png = graph.get_graph(xray=True).draw_mermaid_png()
        with open("graph2.png", "wb") as f:
            f.write(png)
        print("Đã lưu graph2.png")
    except Exception as e:
        print("Không vẽ được PNG:", type(e).__name__, "- dùng file .mmd thay thế")


async def main():
    cv_text = Path("backend/ai/agent/cv.md").read_text(encoding="utf-8")   # file .md đọc bằng read_text, không phải load_json
    graph = build_graph(InMemorySaver())
    cfg = {"configurable": {"thread_id": "demo-1"}}

    out, ask = await run(graph, {"cv_text": cv_text}, cfg)
    print("role_type:", ask["profile"]["role_type"])
    print("skills   :", [x["name_skill"] for x in ask["profile"]["skills"]])
    input("Enter để xác nhận profile...")                       # muốn sửa thì sửa dict ask["profile"] rồi resume
    out, ask = await run(graph, Command(resume=ask["profile"]), cfg)

    for i, t in enumerate(ask["options"], 1):
        print(f'{i}. {t["title"]} - {t["reason"]}')
    while True:
        raw = input("Chọn đúng 3 số (vd 1,3,5): ")
        try:
            chosen = [ask["options"][int(x) - 1]["title"] for x in raw.split(",")]
        except (ValueError, IndexError):
            chosen = []
        out, ask = await run(graph, Command(resume=chosen), cfg)
        if ask is None:
            break
        print("!!", ask.get("error"))
    print("Đã chọn:", out["target_titles"])


    for t in out["target_titles"]:
        js = [j for j in out["jobs"] if j["search_title"] == t]
        print(f"  {t}: {len(js)} JD", [(j["company"], len(j["description"])) for j in js[:3]])

    # jds = [
    #     jd.model_dump(mode="json") if hasattr(jd, "model_dump") else jd
    #     for jd in out.get("jds", [])
    # ]
    # print(f"\nTổng số JD đã extract: {len(jds)}")
    # print(json.dumps(jds, indent=2, ensure_ascii=False))
    print_results_rich(out)    # hoặc print_results(out) nếu không muốn cài rich
    dump_debug(out)      

if __name__ == "__main__":
    import sys
    if "--draw" in sys.argv:
        draw()
    if "--main" in sys.argv:
        import asyncio
        asyncio.run(main())