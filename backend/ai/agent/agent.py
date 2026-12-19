import os
from pathlib import Path


from dotenv import load_dotenv
from langchain.agents import create_agent
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, RetryPolicy, interrupt, Send

from .utils import load_yml
from .schema import SchemaCVResponse, TitleSuggestions, DiscoveryState
from .scrape import scrape_linkedin_job

load_dotenv()

LLM_MODEL = os.getenv("LLM_MODEL")
RETRY = RetryPolicy(max_attempts=3, retry_on=Exception)   # ValidationError là ValueError nên phải khai báo retry_on
config_yaml = load_yml("backend/ai/agent/config.yml")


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


# ---------------------------------------------------------------- graph
def build_graph(checkpointer):
    g = StateGraph(DiscoveryState)
    g.add_node("extract_profile", extract_profile, retry_policy=RETRY)
    g.add_node("confirm_profile", confirm_profile)
    g.add_node("suggest_titles", suggest_titles, retry_policy=RETRY)
    g.add_node("select_titles", select_titles)
    g.add_node("scrape_job", scrape_job, retry_policy=RETRY)
    

    g.add_edge(START, "extract_profile")
    g.add_edge("extract_profile", "confirm_profile")
    g.add_edge("confirm_profile", "suggest_titles")
    g.add_edge("suggest_titles", "select_titles")
    g.add_conditional_edges("select_titles", fan_out_scrape, ["scrape_job"])

    g.add_edge("scrape_job", END)
    return g.compile(checkpointer=checkpointer)


async def run(graph, payload, cfg):
    out = await graph.ainvoke(payload, cfg)          # node async => phải dùng ainvoke
    intr = out.get("__interrupt__")
    return out, (intr[0].value if intr else None)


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


if __name__ == "__main__":
    import asyncio
    asyncio.run(main())