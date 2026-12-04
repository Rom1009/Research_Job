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
    def __init__(self, model ,base_url ,api_key = None,  extra_body=None, max_workers = 8):
        super().__init__()
        from openai import OpenAI 
        self.extra_body = extra_body or {}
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
        if self.extra_body: kw["extra_body"] = self.extra_body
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


# =====================================================================
# 3. TOOLS + ReAct
# =====================================================================
_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.Pow: operator.pow, ast.USub: operator.neg}

# Ham tinh toan de quy de lay ra gia tri num va op
def _safe_eval(node):
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value

    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_safe_eval(node.left), _safe_eval(node.right))

    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS: 
        return _OPS[type(node.op)](_safe_eval(node.operand))

    raise ValueError("Bieu thuc khong hop le")

def calculator(expression):
    v = _safe_eval(ast.parse(expression, mode = "eval").body)
    return str(int(v)) if float(v).is_integer() else str(round(v, 4))

FAKE_DB = {"doanh thu": "Doanh thu năm 2023 của Alpha đạt 480 tỷ đồng.",
           "chi phí": "Chi phí hoạt động năm 2023 của Alpha là 300 tỷ đồng."}

def search(query):
    hits = [v for k, v in FAKE_DB.items() if k in query.lower()]
    filler = [f"Tin thị trường số {i}: biến động chung, không liên quan." for i in range(30)]
    for i, h in enumerate(hits):
        filler.insert(15 + i, h)
    return "\n".join(filler)

TOOL_SPECS = [
    {
        "type": "function",
        "function": {
            "name": "calculator",
            "description": "Evaluate a mathematical expression, such as '480-300'.",
            "parameters": {
                "type": "object", 
                "properties": {
                    "expression": {
                        "type": "string",
                        "description": "The mathematical expression to evaluate"
                    }
                },
                "required": ["expression"]
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "search",
            "description": ("Tra cứu thông tin về công ty (doanh thu, chi phí...). "
                            "Mỗi lần gọi chỉ tra MỘT chủ đề. Luôn phải truyền tham số 'query'."),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {
                        "type": "string",
                        "description": "Từ khoá ngắn gọn, ví dụ: 'doanh thu Alpha 2023' hoặc 'chi phí Alpha 2023'."
                    }
                },
                "required": ["query"]
            }
        }
    }
]

TOOL_IMPL = {"calculator": calculator, "search": search}

def run_tool(tc):
    fn = TOOL_IMPL.get(tc["name"])
    if fn is None:
        return f"Error: tool '{tc['name']}' doesn't exist"
    try:
        return fn(**tc["args"])
    except Exception as e:
        return f"Error: {e}"

REACT_SYSTEM = ("Bạn là agent. Trước mỗi lần gọi tool, nêu ngắn gọn bạn đang nghĩ gì. "
                "Khi đã đủ thông tin thì trả lời cuối cùng. Không đoán số liệu, hãy tra cứu.")

# =====================================================================
# 4. CONTEXT ROT: các cách chống
# =====================================================================

def approx_tokens(messages):
    return sum(len(json.dumps(m, ensure_ascii=False)) for m in messages)

def compress_observation(obs, query, max_chars=300):
    """Cách 1 - nén NGAY khi nhận tool result, giữ câu liên quan tới truy vấn.
    (Cắt đầu/đuôi sẽ mất câu quan trọng nằm giữa; lọc theo query thì không.)"""
    if len(obs) <= max_chars:
        return obs
    q_words = {w for w in re.findall(r"\w+", query.lower()) if len(w) > 2}
    lines = [l for l in obs.split("\n") if l.strip()]
    keep = [l for l in lines if q_words & set(re.findall(r"\w+", l.lower()))]
    out = "\n".join(keep) if keep else lines[0] + " ... " + lines[-1]
    return out[:max_chars] + (" ...[đã nén]" if len(out) > max_chars or keep != lines else "")

class Context:
    def __init__(self, system, task, budget_tokens = 1500, keep_last = 4):
        self.system, self.task = system, task
        self.budget, self.keep_last = budget_tokens, keep_last
        self.summary, self.msgs, self.compactions = "", [], 0

    def messages(self):
        base = [{"role": "system", "content": self.system}, {"role": "user", "content": self.task}]
        if self.summary:
            base.append({"role": "user", "content": "[Tóm tắt tiến độ trước đó]\n" + self.summary})
        return base + self.msgs

    def add_assistant(self, c):
        m = {"role": "assistant", "content": c.text}
        if c.tool_calls:
            m["tool_calls"] = [{
                "id": t["id"],
                "type": "function",
                "function": {
                    "name": t["name"],
                    "arguments": json.dumps(t["args"], ensure_ascii=False)
                }
            } for t in c.tool_calls]
        self.msgs.append(m)

    def add_tool(self, call_id, content):
        self.msgs.append({"role": "tool", "tool_call_id": call_id, "content": content})

    def maybe_compact(self, llm):
        if approx_tokens(self.messages()) <= self.budget or len(self.msgs) <= self.keep_last:
            return False

        cut = len(self.msgs) - self.keep_last
        while cut > 0 and self.msgs[cut]["role"] == "tool":
            cut -= 1
        if cut <= 0:
            return False

        old, self.msgs = self.msgs[:cut], self.msg[cut:]

        lines = []

        for m in old:
            if m["role"] == "assistant" and m.get("tool_calls"):
                f = m["tool_calls"][0]["function"]
                lines.append(f"- gọi {f['name']}({f['arguments']})")
            elif m["role"] == "tool":
                lines.append(f"  -> {m['content'][:200]}")
        comps, _ = llm.chat([{"role": "system", "content": "Bạn là bộ tóm tắt. Giữ lại MỌI số liệu và kết luận quan trọng, bỏ phần thừa."},
                             {"role": "user", "content": "\n".join(lines)}],
                             temperatur = 0,
                             max_tokens = 300
                             )
        self.summary = (self.summary + "\n" + comps[0].text).strip()
        self.compactions += 1
        return True

def react_agent(llm, task, max_steps=8, budget_tokens=1500, compress=True, verbose=True):
    ctx = Context(REACT_SYSTEM, task, budget_tokens)
    for step in range(max_steps):
        if ctx.maybe_compact(llm) and verbose:
            print(f"  (compaction #{ctx.compactions}: context còn ~{approx_tokens(ctx.messages())} token)")
        comps, _ = llm.chat(ctx.messages(), tools=TOOL_SPECS, temperature=0, max_tokens=512)
        c = comps[0]
        ctx.add_assistant(c)
        if verbose and c.text.strip():
            print(f"  [Thought {step}] {c.text.strip()}")
        if not c.tool_calls:
            return {"answer": c.text, "steps": step + 1,
                    "final_ctx_tokens": approx_tokens(ctx.messages()), "compactions": ctx.compactions}
        for tc in c.tool_calls:
            obs = run_tool(tc)
            raw_len = len(obs)
            if compress:
                obs = compress_observation(obs, json.dumps(tc["args"], ensure_ascii=False))
            if verbose:
                print(f"  [Action] {tc['name']}({tc['args']}) -> {raw_len} ký tự, giữ {len(obs)}: {obs[:70]!r}")
            ctx.add_tool(tc["id"], obs)
    return {"answer": None, "status": "max_steps"}  

# =====================================================================
# 7. REPEATED SAMPLING (coverage)
# =====================================================================
def pass_at_k(n, c, k):
    """Ước lượng không chệch: xác suất ít nhất 1 trong k mẫu (rút từ n mẫu, c mẫu đúng) là đúng."""
    return 1.0 if n - c < k else 1.0 - math.comb(n - c, k) / math.comb(n, k)  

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

def demo_react(llm):
    header("3. ReAct agent: Thought -> Action -> Observation")
    llm.reset()
    r = react_agent(llm, AGENT_TASK, budget_tokens=10_000)
    print("Kết quả:", r)
    llm.report("react")

def demo_context(llm):
    header("4. Context rot: so sánh có/không có biện pháp chống")
    for label, compress, budget in [("KHÔNG chống (giữ nguyên tool output dài)", False, 10**9),
                                    ("CÓ nén observation + compaction (ngưỡng thấp để minh hoạ)", True, 230)]:
        llm.reset()
        print(f"\n--- {label} ---")
        r = react_agent(llm, AGENT_TASK, compress=compress, budget_tokens=budget)
        print(f"=> context cuối ~{r['final_ctx_tokens']} token | compaction: {r['compactions']} | đáp án: {r['answer']}")
        llm.report()
    print("\nGhi nhớ: nén ngay khi nhận (rẻ, không phá cache) -> nếu vẫn phình thì compaction theo lô (có phá cache 1 lần).")

def demo_cache(llm):
    header("5. Prompt caching: bố cục prompt quyết định cache hit")
    static = "Bạn là trợ lý. Quy tắc và tài liệu tool: " + " ".join(f"quy_tắc_{i}" for i in range(600))
    questions = [p["q"] for p in PROBLEMS[:3]]
    llm.reset()
    for i, q in enumerate(questions):                       # TỐT: phần tĩnh trước, động sau
        llm.chat([{"role": "system", "content": static}, {"role": "user", "content": q}], temperature=0)
    print("Bố cục TỐT (system tĩnh ở đầu, câu hỏi ở cuối):");  llm.report()
    llm.reset(); llm.seen = []
    for i, q in enumerate(questions):                       # XẤU: chèn thứ thay đổi ở đầu
        stamp = f"[thời gian: {time.time_ns()} | request {i}]\n"
        llm.chat([{"role": "system", "content": stamp + static}, {"role": "user", "content": q}], temperature=0)
    print("Bố cục XẤU (timestamp/uuid chèn ở đầu prompt):");  llm.report()
    print("Quy tắc: system + tool schema cố định ở ĐẦU; chỉ APPEND message mới; thứ đổi liên tục để CUỐI.")
    print("Với vLLM: --enable-prefix-caching, và thêm --enable-prompt-tokens-details để thấy cached_tokens.")

def demo_latency(llm):
    header("6. Prefill vs Decode: đo TTFT và tok/s")
    if getattr(llm, "simulated", False):
        print("(Số liệu dưới đây là MÔ PHỎNG: prefill tỉ lệ token chưa cache, decode cố định/token.)")
    static = "Bạn là trợ lý. " + " ".join(f"ngữ_cảnh_{i}" for i in range(1500))
    msgs = [{"role": "system", "content": static}, {"role": "user", "content": "Tóm tắt trong 1 câu."}]
    llm.seen = [] if hasattr(llm, "seen") else None
    for label in ["lần 1 (cache lạnh)", "lần 2 (cùng prefix, cache ấm)"]:
        r = llm.timed(msgs, max_tokens=64)
        print(f"  {label}: TTFT={r['ttft_ms']:.0f} ms | decode={r['tok_per_s']:.0f} tok/s")
    print("""
  Prefill = xử lý cả prompt song song, bị giới hạn bởi TÍNH TOÁN (compute-bound) -> quyết định TTFT.
  Decode  = sinh từng token, mỗi bước phải đọc lại trọng số + KV cache, bị giới hạn bởi BĂNG THÔNG
            BỘ NHỚ (memory-bound) -> quyết định tok/s.
  Đòn bẩy:
    - Prefill: prefix caching, prompt ngắn gọn, chunked prefill (không để prompt dài chặn các request khác).
    - Decode : batch nhiều request/nhánh (n=...), KV-cache fp8 (--kv-cache-dtype fp8),
               giới hạn max_tokens + stop sequences, speculative decoding (xem `vllm serve --help`).
    - n=8 chỉ prefill 1 lần, 8 nhánh decode chung batch -> rẻ hơn nhiều so với 8 request riêng.""")



def demo_coverage(llm, k_max=32, trials=200):
    header("7. Scaling with Repeated Sampling: coverage vs vote")
    rng = random.Random(1)
    llm.reset()
    stats = []
    for p in PROBLEMS:
        answers, _ = sample_answers(llm, p["q"], n=k_max, temperature=1.0, keep_none=True)
        stats.append((p, answers))
    print(f"{'k':>4} | {'coverage (pass@k)':>18} | {'majority vote @k':>17}")
    for k in (1, 2, 4, 8, 16, 32):
        cov, vote = [], []
        for p, answers in stats:
            n, c = len(answers), sum(a == p["answer"] for a in answers)
            if n < k:
                continue
            cov.append(pass_at_k(n, c, k))
            ok = 0
            for _ in range(trials):
                best, _ = major_vote(rng.sample(answers, k))
                ok += best == p["answer"]
            vote.append(ok / trials)
        print(f"{k:>4} | {sum(cov)/len(cov):>17.0%} | {sum(vote)/len(vote):>16.0%}")
    print("""
  coverage = xác suất TỒN TẠI ít nhất 1 mẫu đúng trong k mẫu. Nó tăng đều theo k (gần log-linear).
  vote chỉ bắt kịp coverage khi đáp án đúng là đáp án PHỔ BIẾN NHẤT; bài khó (p thấp) thì lỗi hệ thống
  thắng phiếu. Để biến coverage thành accuracy cần VERIFIER tách đúng/sai:""")
    hit = 0
    for p, answers in stats:
        truth = normalize(calculator(p["expr"]))            # verifier: tính lại bằng tool
        hit += any(a == truth for a in answers if a)
    print(f"  Verifier (tính lại bằng calculator) chọn được đáp án đúng ở {hit}/{len(stats)} bài với k={k_max}.")
    llm.report("coverage")

DEMOS = {"cot": demo_cot, "sc": demo_sc,  "react": demo_react, "context": demo_context,
         "cache": demo_cache, "latency": demo_latency, "coverage": demo_coverage}

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("part", choices=list(DEMOS) + ["all"])
    ap.add_argument("--backend", choices=["mock", "vllm"], default="mock")
    ap.add_argument("--base-url", default="http://localhost:8000/v1")
    ap.add_argument("--model", default="Qwen/Qwen2.5-7B-Instruct")
    ap.add_argument("--reasoning-effort", default=None)
    ap.add_argument("--reasoning-format", default=None)

    a = ap.parse_args()
    extra = {k: v for k, v in [("reasoning_effort", a.reasoning_effort),
                           ("reasoning_format", a.reasoning_format)] if v}
    llm = (MockLLM(PROBLEMS + [AGENT_PROBLEM]) if a.backend == "mock"
           else GroqBackend(base_url = a.base_url,model =  a.model, extra_body=extra))
    for name in (DEMOS if a.part == "all" else [a.part]):
        DEMOS[name](llm)


if __name__ == "__main__":
    load_dotenv()
    # print(random.Random(2026).random())
    main()

