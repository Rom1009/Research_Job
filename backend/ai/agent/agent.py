import os
from pathlib import Path
import json
import time
import numpy as np

from sklearn.feature_extraction.text import TfidfVectorizer
from dotenv import load_dotenv
from langchain.agents import create_agent
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, RetryPolicy, interrupt, Send

from .rank import BGEM3Encoder, cv_to_dense_query, cv_to_sparse_query, jd_to_dense_doc, jd_to_sparse_doc
from .utils import load_yml
from .schema import SchemaCVResponse, TitleSuggestions, DiscoveryState, LLMJDSchema
from .scrape import scrape_linkedin_job
from .job import llm_structure_jd
from .score import _rrf_scores, _zscore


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

# def fan_out_score(s: DiscoveryState) -> list[Send]:
#     profile = s["profile"]
#     return [Send("score", {
#         "job_id": j["job_id"], "job": j, "cv": profile
#     }) for j in s["jds"]]

# def score(inp: dict) -> dict:
#     cv_obj = SchemaCVResponse.model_validate(inp["cv"])
#     jd_obj = LLMJDSchema.model_validate(inp["job"])

#     dense_cv = cv_to_dense_query(cv_obj)
#     sparse_cv = cv_to_sparse_query(cv_obj)
#     dense_jd = jd_to_dense_doc(jd_obj)
#     sparse_jd = jd_to_sparse_doc(jd_obj)

#     jd_matrix_sparse = tfidf.fit_transform(sparse_jd)        # fit MỘT LẦN trên cả 22 JD
#     cv_matrix_sparse = tfidf.transform([sparse_cv]) 
#     scores_sparse = (cv_matrix_sparse @ jd_matrix_sparse.T).toarray().ravel()

#     vecs = embed.encode([dense_cv] + list(dense_jd))
#     score_dense = vecs["dense"][1:] @ vecs["dense"][0]

#     return {
#         "score": [{
#             "job_id": inp["job_id"],
#             "score_dense": score_dense,
#             "score_sparse": scores_sparse
#         }]
#     }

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


def rank(s: DiscoveryState) -> list:
    jds = s.get("jds", [])
    if not jds:
        return {"ranked": []}

    score = s["score"]
    score_dense = np.array([item["score_dense"] for item in score], dtype=float)
    score_sparse = np.array([item["score_sparse"] for item in score], dtype=float)

    order_dense = np.argsort(-score_dense)
    order_sparse = np.argsort(-score_sparse)

    rrf = _rrf_scores([order_dense, order_sparse], n=len(jds), k=10)
    zfuse = 0.5 * _zscore(score_dense) + 0.5 * _zscore(score_sparse)
    final_order = np.argsort(-rrf)

    ranked = [
        {
            "rank": rank,
            "job_id": jds[idx].get("job_id", f"jd_{idx}"),
            "score_dense": round(float(score_dense[idx]), 4),
            "score_sparse": round(float(score_sparse[idx]), 4),
            "score_rrf": round(float(rrf[idx]), 4),
            "score_zfuse": round(float(zfuse[idx]), 4),
            "jd": jds[idx],
        }
        for rank, idx in enumerate(final_order, 1)
    ]
    return {"ranked": ranked}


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
    

    g.add_edge(START, "extract_profile")
    g.add_edge("extract_profile", "confirm_profile")
    g.add_edge("confirm_profile", "suggest_titles")
    g.add_edge("suggest_titles", "select_titles")
    g.add_conditional_edges("select_titles", fan_out_scrape, ["scrape_job"])
    g.add_conditional_edges("scrape_job", fan_out_extract_jd, ["extract_jd"])
    # g.add_conditional_edges("extract_jd", fan_out_score, ["score"])
    g.add_edge("extract_jd", "score")
    g.add_edge("score", "rank_jobs")
    g.add_edge("rank_jobs", END)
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
    for item in out.get("score", []):
        print(f"\n--- job_id: {item['job_id']} ---")
        print("score_dense :", str(item["score_dense"]))
        print("score_sparse:", str(item["score_sparse"]))

    print("\nTop 5 JD phù hợp nhất:")
    for item in out.get("ranked", [])[:5]:
        print(
            f"  #{item['rank']} | {item['job_id']} "
            f"| dense={item['score_dense']} "
            f"| sparse={item['score_sparse']} "
            f"| rrf={item['score_rrf']}"
        )

if __name__ == "__main__":
    import sys
    if "--draw" in sys.argv:
        draw()
    if "--main" in sys.argv:
        import asyncio
        asyncio.run(main())