import os
from openai import OpenAI
from dotenv import load_dotenv

load_dotenv()

# Khởi tạo client kết nối tới Groq server
client = OpenAI(
    base_url="https://api.groq.com/openai/v1",
    api_key=os.environ.get("GROQ_API_KEY"),  # Hoặc thay bằng chuỗi API key trực tiếp của bạn
)

def start_chat_session():
    # Khởi tạo danh sách lưu lịch sử đoạn chat
    messages = [
        {"role": "system", "content": "You are a helpful and concise AI assistant."}
    ]
    
    print("🤖 Đã khởi tạo đoạn chat với Groq (Gõ 'exit' hoặc 'quit' để thoát).\n")
    
    while True:
        try:
            # Nhận input từ người dùng
            user_input = input("User: ")
            if user_input.lower() in ["exit", "quit"]:
                print("👋 Đã kết thúc đoạn chat.")
                break
            if not user_input.strip():
                continue
            
            # Thêm tin nhắn của người dùng vào lịch sử
            messages.append({"role": "user", "content": user_input})
            
            # Gửi request tới Groq API
            response = client.chat.completions.create(
                model="qwen/qwen3.8-27b",  # Bạn có thể đổi sang model khác tuỳ ý
                messages=messages,
                temperature=0.7,
                max_tokens=512,
            )
            # Lấy và in phản hồi từ assistant
            assistant_reply = response.choices[0].message.content
            print(f"\nGroq: {assistant_reply}\n" + "-"*50)
            
            # Lưu phản hồi vào lịch sử để giữ ngữ cảnh cho các câu hỏi sau
            messages.append({"role": "assistant", "content": assistant_reply})
            
        except KeyboardInterrupt:
            print("\n👋 Đã thoát đoạn chat.")
            break
        except Exception as e:
            print(f"❌ Lỗi xảy ra: {e}\n")

if __name__ == "__main__":
    start_chat_session()