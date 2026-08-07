"""探测 key 属于哪个 OpenAI 兼容服务商并测连通。"""
import json
import os
import urllib.request

KEY = os.environ.get("DEEPSEEK_API_KEY", "")  # 从环境变量读取，勿硬编码

CANDIDATES = [
    ("https://api.openai.com/v1", ["gpt-4o-mini"]),
    ("https://api.deepseek.com/v1", ["deepseek-chat"]),
    ("https://api.deepseek.com", ["deepseek-chat"]),
    ("https://dashscope.aliyuncs.com/compatible-mode/v1", ["qwen-plus"]),
    ("https://api.moonshot.cn/v1", ["moonshot-v1-8k"]),
    ("https://open.bigmodel.cn/api/paas/v4", ["glm-4-flash"]),
    ("https://api.anthropic.com", ["claude-3-5-sonnet-20241022"]),
    ("https://api.siliconflow.cn/v1", ["Qwen/Qwen2.5-7B-Instruct"]),
]

for base, models in CANDIDATES:
    for model in models:
        body = json.dumps({"model": model,
                           "messages": [{"role": "user", "content": "hi"}],
                           "max_tokens": 8}).encode()
        url = base.rstrip("/") + "/chat/completions"
        req = urllib.request.Request(url, data=body, method="POST",
                                     headers={"Content-Type": "application/json",
                                              "Authorization": "Bearer " + KEY})
        try:
            r = urllib.request.urlopen(req, timeout=20)
            print(f"OK   {base}  model={model}  status={r.status}")
            print("     ", r.read().decode()[:160])
            break
        except urllib.error.HTTPError as e:
            print(f"HTTP {e.code} {base}  model={model}  {e.read().decode()[:120]}")
        except Exception as e:
            print(f"ERR  {base}  model={model}  {str(e)[:120]}")
