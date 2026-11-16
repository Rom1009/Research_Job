import argparse, ast, json, math, operator, random, re, time 
from collections import Counter
from dataclasses import dataclass, field
# from groq import Groq
from dotenv import load_dotenv
import os
from concurrent.futures import ThreadPoolExecutor

@dataclass
class Completion:
    text: str
    tool_calls: list = field(default_factory=list)
    finish_reason: str = "stop"


@dataclass
class Usage:
    prompt_tokens: int = 0
    cached_tokens: int = 0
    completion_tokens: int = 0

    def add(self, o):
        self.prompt_tokens += o.prompt_tokens
        self.cached_tokens += o.cached_tokens
        self.completion_tokens += o.completion_tokens


class BaseLLM:
    def __init__(self):
        self.total = Usage()

    def chat(self, messages, n = 1, temperature = 0.7, max_tokens = 1024, tools = None, stop = None):
        comp, usage = self._chat(messages, n, temperature, max_tokens, tools, stop)
        self.total.add(usage)
        return comp, usage 

    def report(self, label = ""):
        t = self.total
        hit = t.cached_tokens / t.prompt_tokens * 100 if t.prompt_tokens else 0
        print(f"  [usage{' ' + label if label else ''}] prompt={t.prompt_tokens} "
        f"(cache hit {hit:.0f}%) | completion={t.completion_tokens}")

    def reset(self):
        self.total = Usage()

class GroqBackend(BaseLLM):
    def __init__(self, model ,base_url ,api_key = None, max_workers = 8):
        super().__init__()
        from openai import OpenAI 
        self.client = OpenAI(
            base_url="https://api.groq.com/openai/v1",
            api_key=os.environ.get("GROQ_API_KEY"),
            max_retries=6
        )
        self.model = model
        self.max_workers = max_workers

    def _one(self, messages, temperature, max_tokens, tools, stop):
        kw = dict(model = self.model, messages = messages, temperature = temperature, max_tokens = max_tokens)

        if tools: kw["tools"] = tools
        if stop: kw["stop"] = stop
        r = self.client.chat.completions.create(**kw)
        c = r.choices[0]
        tcs = [
            {"id": t.id, "name": t.function.name, "args": json.loads(t.function.arguments or "{}")}
            for t in (c.message.tool_calls or [])    
        ]

        d = getattr(r.usage, "prompt_tokens_details", None)
        cached = (getattr(d, "cached_tokens", 0) or 0) if d else 0
        return (Completion(c.message.content or "", tcs, c.finish_reason),
                Usage(r.usage.prompt_tokens, cached, r.usage.completion_tokens))

    def _chat(self, messages, n, temperature, max_tokens, tools, stop):
        with ThreadPoolExecutor(min(n, self.max_workers)) as ex:
            results = list(ex.map(
                lambda _: self._one(messages, temperature, max_tokens, tools, stop),
                range(n)
            ))

        comps = [c for c,_ in results]
        usage = Usage(
            sum(u.prompt_tokens for _, u in results),
            sum(u.cached_tokens for _, u in results),
            sum(u.completion_tokens for _, u in results)
        )

        return comps, usage

    def _timed(self, messages, max_tokens = 128):
        r = self.client.chat.completions.create(
            model = self.model, messages = messages, max_tokens = max_tokens, temperature = 0
        )
        u = r.usage
        pt, ct = getattr(u , "prompt_time", None), getattr(u, "completion_time", None)

        if pt is not None and ct:
            return {
                "ttft_ms": pt*1e3,
                "tok_per_s": u.completion_tokens / ct,
                "tokens": u.completion_tokens,
                "queue_ms": (getattr(u, "queue_time", 0) or 0) * 1e3
            }

        return self._timed_steam(messages,max_tokens)

    def _timed_steam(self, messages, max_tokens):
        t0, first, n = time.perf_counter(), None, 0
        stream = self.client.chat.completions.create(
            model = self.model, messages = messages, 
            max_tokens = max_tokens, temperature=0, stream=True
        )

        for ch in stream:
            if ch.choices and ch.choices[0].delta.content:
                first = first or time.perf_counter()
                n += 1

        t1 = time.perf_counter()
        first = first or t1
        return {
            "ttft_ms": (first - t0) * 1e3,
            "tok_per_s": (n - 1) / max(t1 - first, 1e-9) if n > 1 else 0.0, 
            "tokens": n
        }

class MockLLM(BaseLLM):
    def __init__(self, problems, seed = 0):
        super().__init__()
        self.rng = random.Random(seed)
        self.by_q = {p["q"]: p for p in problems}
        self.seen, self.step, self.last_usage = [], {}, Usage()
        self.simulated = True 

    def _prefix_hit(self, toks):
        best = 0
        for old in self.seen:
            k = 0
            for a,b in zip(old, toks):
                if a != b: break
                k += 1

            best = max(best, k)

        self.seen = (self.seen + [toks])[-64:]
        return best
    
    def _chat(self, messages, n, temperature, max_tokens, tools, stop):
        toks = " ".join(json.dumps(m, ensure_ascii=False) for m in messages).split()
        cached = self._prefix_hit(toks)
        comps = [self._one(messages, temperature, tools) for _ in range(n)]
        ctoks = sum(len(c.text.split()) + 8 * len(c.tool_calls) for c in comps)
        self.last_usage = Usage(len(toks), cached, ctoks)
        return comps, self.last_usage

    def _one(self, messages, temperature, tools):
        if messages[0]["role"] == "system" and messages[0]["content"].startswith("Bạn là bộ tóm tắt"):
            return Completion("Tóm tắt: " + messages[1]["content"][:300])
        task = next(m["content"] for m in messages if m["role"] == "user")
        prob = self.by_q.get(task)
        if prob is None:
            return Completion("Xin lỗi, mình không biết. \\boxed{0}")
        if tools:                                       # chế độ agent: đi theo plan
            i = self.step.get(task, 0)
            self.step[task] = i + 1
            if i < len(prob["plan"]):
                name, args = prob["plan"][i]
                return Completion(f"Mình cần dùng {name} để lấy thông tin còn thiếu.",
                                  [{"id": f"call_{i}", "name": name, "args": args}], "tool_calls")
            self.step[task] = 0
            return Completion(f"Kết quả cuối cùng: {prob['answer']}")
        # chế độ CoT: đúng với xác suất p, sai thì lệch về 1 đáp án sai "phổ biến"
        if temperature > 0 and self.rng.random() < 0.04:
            return Completion("Bước 1: ... (bị cắt giữa chừng", finish_reason="length")
        truth = int(prob["answer"])
        if temperature == 0:
            ans = truth if prob["p"] >= 0.5 else truth + 1
        elif self.rng.random() < prob["p"]:
            ans = truth
        elif self.rng.random() < 0.6:
            ans = truth + 1                              # lỗi hệ thống phổ biến
        else:
            ans = truth + self.rng.choice([-7, -3, 2, 5, 9])
        return Completion(f"Bước 1: phân tích đề. Bước 2: tính toán. \\boxed{{{ans}}}")

    def timed(self, messages, max_tokens=128):
        _, u = self.chat(messages, n=1, temperature=0, max_tokens=max_tokens)
        uncached = u.prompt_tokens - u.cached_tokens
        ttft = 15 + 0.25 * uncached               # prefill: tính toán theo số token CHƯA cache
        return {"ttft_ms": ttft, "tok_per_s": 1000 / 12, "tokens": max_tokens}   # decode: 12ms/token


# =====================================================================
# 1. CoT + TRÍCH ĐÁP ÁN
# =====================================================================
COT_SYSTEM = ("Bạn là chuyên gia giải toán. Suy luận từng bước ngắn gọn, "
              "rồi ghi đáp án số cuối cùng dưới dạng \\boxed{kết_quả}.")

def extract_boxed(text: str):
    start = text.rfind("\\boxed{")
    if start == -1:
        return None
    i, depth, buf = start + len("\\boxed{"), 1, []
    while i < len(text):
        c = text[i]
        if c == "{": depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return "".join(buf).strip()
        buf.append(c)
        i += 1
    return None

def normalize(ans):
    """'31', '31 quả', '31.0' -> '31' để phiếu không bị chia nhỏ."""
    ans = ans.replace(",", "").replace("\\%", "").replace("$", "")
    m = re.search(r"-?\d+(?:\.\d+)?", ans)
    if not m:
        return ans.strip().lower()
    x = float(m.group())
    return str(int(x)) if x.is_integer() else str(x)

def solve_cot(llm, question, temperature=0.0):
    comps, _ = llm.chat([{"role": "system", "content": COT_SYSTEM},
                         {"role": "user", "content": question}],
                        temperature=temperature, max_tokens=1024)
    raw = extract_boxed(comps[0].text)
    return normalize(raw) if raw else None


# =====================================================================
# DEMOS
# =====================================================================
PROBLEMS = [
    {"q": "Có 3 giỏ táo, mỗi giỏ 12 quả. Ăn 4 quả, cho bạn 5 quả. Còn bao nhiêu quả?",
     "expr": "3*12-4-5", "answer": "27", "p": 0.80},
    {"q": "Một cửa hàng có 250 áo, bán 40% rồi nhập thêm 30. Còn bao nhiêu áo?",
     "expr": "250-250*0.4+30", "answer": "180", "p": 0.55},
    {"q": "Xe đi 3 giờ với 45 km/h rồi 2 giờ với 60 km/h. Tổng quãng đường (km)?",
     "expr": "3*45+2*60", "answer": "255", "p": 0.40},
    {"q": "Lớp có 5 hàng, mỗi hàng 7 bàn, mỗi bàn 2 em; 9 em vắng. Có mặt bao nhiêu em?",
     "expr": "5*7*2-9", "answer": "61", "p": 0.25},
    {"q": "Mua 7 hộp, mỗi hộp 18 cái, chia đều cho 6 người, mỗi người lấy thêm 2 cái. Mỗi người có?",
     "expr": "7*18/6+2", "answer": "23", "p": 0.12},
    {"q": "Bể có 600 lít, mở vòi A chảy 15 lít/phút trong 20 phút, vòi B xả 8 lít/phút trong 25 phút. Còn?",
     "expr": "600+15*20-8*25", "answer": "700", "p": 0.06},
]
AGENT_TASK = "Công ty Alpha năm 2023 có doanh thu và chi phí bao nhiêu? Tính lợi nhuận (tỷ đồng)."
AGENT_PROBLEM = {"q": AGENT_TASK, "answer": "180",
                 "plan": [("search", {"query": "doanh thu Alpha 2023"}),
                          ("search", {"query": "chi phí Alpha 2023"}),
                          ("calculator", {"expression": "480-300"})], "p": 1}


def header(t):
    print("\n" + "=" * 70 + f"\n{t}\n" + "=" * 70)

def show_cot(llm, question, temperature=0.0, max_tokens=2048):
    comps, usage = llm.chat([{"role": "system", "content": COT_SYSTEM},
                             {"role": "user", "content": question}],
                            temperature=temperature, max_tokens=max_tokens)
    c = comps[0]
    raw = extract_boxed(c.text)
    print("\n--- Lời giải của model ---")
    print(c.text.strip() or "(rỗng)")
    print("\n--- Kết quả ---")
    print(f"Đáp án trích được : {normalize(raw) if raw else None}")
    cut = "  <-- BỊ CẮT, hãy tăng max_tokens" if c.finish_reason == "length" else ""
    print(f"finish_reason     : {c.finish_reason}{cut}")
    print(f"Token             : prompt={usage.prompt_tokens}, completion={usage.completion_tokens}")
    return c


# Self-consistency 

def sample_answers(llm, question, n, temperature = 0.8, keep_none = False):
    comps,_ = llm.chat([
        {"role": "system", "content": COT_SYSTEM},
        {"role": "user", "content": question}
    ], n = n, temperature = temperature, max_tokens = 512)

    answer, truncated = [], 0
    for c in comps:
        raw = None if c.finish_reason == "length" else extract_boxed(c.text)

        if c.finish_reason == "length":
            truncated += 1

        if raw:
            answer.append(normalize(raw))
        elif keep_none:
            answer.append(None)

    return answer, truncated

def major_vote(answer):
    answers = [a for a in answer if a is not None]
    if not answers:
        return None, 0.0
    best, cnt = Counter(answers).most_common(1)[0]
    return best, cnt / len(answers)

def adaptive_vote(llm, question, batch = 3, max_n = 15, threshold = 0.8):
    answers = []
    while len(answers) < max_n:
        new, _ = sample_answers(llm, question, batch)
        answers += new
        best, conf = major_vote(answers)
        if len(answers) >= batch and conf >= threshold:
            break

    return {"answer": best, "confidence": conf, "sample": len(answers)}

        

def demo_cot(llm):
    header("1. CoT: suy luận từng bước + trích đáp án có cấu trúc")
    p = PROBLEMS[0]
    print(f"Câu hỏi: {p['q']}\nĐáp án chuẩn: {p['answer']}")
    show_cot(llm, p["q"])


def demo_sc(llm):
    header("2. Self-consistency: nhiều nhánh -> bỏ phiếu")
    p = PROBLEMS[2]
    llm.reset()
    answers, trunc = sample_answers(llm, p["q"], n=8)
    best, conf = major_vote(answers)
    print(f"Phiếu: {dict(Counter(answers))} | bị cắt: {trunc}")
    print(f"Chốt: {best} (đồng thuận {conf:.0%}) | đáp án chuẩn: {p['answer']}")
    llm.report("fixed n=8")
    for i in (0, 3):
        llm.reset()
        r = adaptive_vote(llm, PROBLEMS[i]["q"])
        print(f"Adaptive bài p={PROBLEMS[i]['p']}: {r} (chuẩn {PROBLEMS[i]['answer']})")
        llm.report("adaptive")
    print("=> Bài dễ dừng sớm (ít mẫu), bài khó tốn nhiều mẫu hơn. Độ đồng thuận = tín hiệu độ khó.")

DEMOS = {"cot": demo_cot, "sc": demo_sc}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("part", choices=list(DEMOS) + ["all"])
    ap.add_argument("--backend", choices=["mock", "vllm"], default="mock")
    ap.add_argument("--base-url", default="http://localhost:8000/v1")
    ap.add_argument("--model", default="Qwen/Qwen2.5-7B-Instruct")
    a = ap.parse_args()
    llm = (MockLLM(PROBLEMS + [AGENT_PROBLEM]) if a.backend == "mock"
           else GroqBackend(base_url = a.base_url,model =  a.model))
    for name in (DEMOS if a.part == "all" else [a.part]):
        DEMOS[name](llm)


if __name__ == "__main__":
    load_dotenv()
    # print(random.Random(2026).random())
    main()

