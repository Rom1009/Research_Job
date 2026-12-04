import asyncio
import random
import time
from dataclasses import dataclass
from typing import Callable, Awaitable
from tenacity import (
    retry,
    stop_after_attempt,
    wait_random_exponential,
    retry_if_exception_type,
)

# =====================================================================
# ĐỊNH NGHĨA CÁC LOẠI LỖI (Transient vs Permanent)
# =====================================================================
class TransientLLMError(Exception):
    """Lỗi tạm thời: 429 Rate Limit, 503 Overloaded, Timeout -> NÊN RETRY"""
    pass

class PermanentLLMError(Exception):
    """Lỗi vĩnh viễn: 401 Sai Key, 400 Bad Request -> KHÔNG RETRY"""
    pass

class CircuitOpenError(Exception):
    """Cầu dao đang ngắt mạch -> BỎ QUA NGAY LẬP TỨC"""
    pass


# =====================================================================
# LỚP 2: CIRCUIT BREAKER (Cầu dao ngắt mạch cho từng Model)
# =====================================================================
class CircuitBreaker:
    def __init__(self, name: str, failure_threshold: int = 3, recovery_timeout: float = 10.0):
        self.name = name
        self.failure_threshold = failure_threshold  # Số lần fail liên tiếp để ngắt mạch
        self.recovery_timeout = recovery_timeout    # Thời gian chờ hồi phục (giây)
        
        self.state = "CLOSED"  # CLOSED | OPEN | HALF_OPEN
        self.failure_count = 0
        self.last_failure_time = 0.0

    def allow_request(self) -> bool:
        if self.state == "CLOSED":
            return True
        
        if self.state == "OPEN":
            # Kiểm tra xem đã hết thời gian phạt chưa để chuyển sang thăm dò
            if time.time() - self.last_failure_time >= self.recovery_timeout:
                self.state = "HALF_OPEN"
                print(f"  [CB:{self.name}] Chuyển sang HALF-OPEN (cho phép 1 request thăm dò)")
                return True
            return False
        
        # Nếu đang HALF_OPEN, cho phép request đi qua để test
        return True

    def record_success(self):
        if self.state != "CLOSED":
            print(f"  [CB:{self.name}] Hồi phục thành công -> Đóng mạch (CLOSED)")
        self.state = "CLOSED"
        self.failure_count = 0

    def record_failure(self):
        self.failure_count += 1
        self.last_failure_time = time.time()
        if self.failure_count >= self.failure_threshold or self.state == "HALF_OPEN":
            if self.state != "OPEN":
                print(f"  [CB:{self.name}] Lỗi vượt ngưỡng ({self.failure_count}) -> NGẮT MẠCH (OPEN) trong {self.recovery_timeout}s!")
            self.state = "OPEN"


# =====================================================================
# LỚP 1: RETRY + EXPONENTIAL BACKOFF + FULL JITTER
# =====================================================================
@retry(
    # Chỉ retry nếu gặp lỗi Transient (429, 503, Timeout)
    retry=retry_if_exception_type(TransientLLMError),
    # Tối đa 2 lần thử (1 lần gốc + 1 lần retry) để không bắt user đợi lâu
    stop=stop_after_attempt(2),
    # Exponential Backoff + Full Jitter (chờ ngẫu nhiên từ 0.5s đến 2s)
    wait=wait_random_exponential(multiplier=0.5, max=2.0),
    reraise=True,
)
async def call_model_with_retry(model_fn: Callable[[str], Awaitable[str]], prompt: str) -> str:
    return await model_fn(prompt)


# =====================================================================
# LỚP 3: MODEL FALLBACK (Kết hợp Circuit Breaker + Retry cho từng Model)
# =====================================================================
@dataclass
class ModelEndpoint:
    name: str
    fn: Callable[[str], Awaitable[str]]
    cb: CircuitBreaker

class ResilientLLMRouter:
    def __init__(self, endpoints: list[ModelEndpoint]):
        self.endpoints = endpoints

    async def generate(self, prompt: str) -> str:
        last_error = None

        for ep in self.endpoints:
            # 1. Kiểm tra cầu dao trước khi gọi
            if not ep.cb.allow_request():
                print(f"  [Router] Bỏ qua {ep.name} (0ms) vì Circuit Breaker đang OPEN.")
                continue

            # 2. Gọi model kèm lớp Retry + Jitter
            try:
                print(f"  [Router] Đang gọi {ep.name}...")
                result = await call_model_with_retry(ep.fn, prompt)
                ep.cb.record_success()
                return result
            except Exception as e:
                print(f"  [Router] {ep.name} thất bại: {type(e).__name__} - {e}")
                ep.cb.record_failure()
                last_error = e
                # Tự động vòng lặp sang model dự phòng tiếp theo!

        raise RuntimeError(f"Tất cả LLM endpoints đều thất bại. Lỗi cuối: {last_error}")


# =====================================================================
# LỚP 4: GRACEFUL DEGRADATION (Lớp phòng thủ ngoài cùng cho App)
# =====================================================================
def fallback_faq_search(prompt: str) -> str:
    """Phương án dự phòng không cần LLM (tra cứu rule-based / cache)"""
    return (
        "[Chế độ dự phòng] Hệ thống AI đang quá tải. "
        "Dưới đây là tài liệu hướng dẫn khớp với câu hỏi của bạn: https://docs.example.com/faq"
    )

async def ask_assistant(router: ResilientLLMRouter, prompt: str) -> str:
    try:
        return await router.generate(prompt)
    except Exception as e:
        print(f"  [Degradation] Kích hoạt hạ cánh an toàn vì: {e}")
        return fallback_faq_search(prompt)


# =====================================================================
# GIẢ LẬP CHẠY THỰC TẾ QUA CÁC KỊCH BẢN SỰ CỐ
# =====================================================================
claude_is_down = True
gpt_is_down = False

async def mock_claude_api(prompt: str) -> str:
    await asyncio.sleep(0.2)
    if claude_is_down:
        raise TransientLLMError("529 Anthropic Overloaded")
    return f"Claude trả lời: {prompt}"

async def mock_gpt_api(prompt: str) -> str:
    await asyncio.sleep(0.2)
    if gpt_is_down:
        raise TransientLLMError("503 OpenAI Server Error")
    return f"GPT-4o trả lời: {prompt}"

async def main():
    router = ResilientLLMRouter([
        ModelEndpoint("claude-sonnet", mock_claude_api, CircuitBreaker("claude", failure_threshold=2, recovery_timeout=3.0)),
        ModelEndpoint("gpt-4o", mock_gpt_api, CircuitBreaker("gpt", failure_threshold=2, recovery_timeout=3.0)),
    ])

    # --- KỊCH BẢN 1: Claude sập, GPT sống ---
    for i in range(1, 4):
        print(f"\n--- Request #{i} ---")
        ans = await ask_assistant(router, "Hướng dẫn cấu hình Docker?")
        print(f"=> KẾT QUẢ TRẢ VỀ USER: {ans}")

    # --- KỊCH BẢN 2: Cả Claude và GPT đều sập ---
    print("\n=== SỰ CỐ NGHIÊM TRỌNG: CẢ 2 HÃNG ĐỀU SẬP ===")
    global gpt_is_down
    gpt_is_down = True

    print("\n--- Request #4 ---")
    ans = await ask_assistant(router, "Hướng dẫn cấu hình Docker?")
    print(f"=> KẾT QUẢ TRẢ VỀ USER: {ans}")

if __name__ == "__main__":
    asyncio.run(main())