"""测试 OPENAI_API_KEY 通道可用性。"""
import json
import os
import urllib.request

key = os.environ.get("OPENAI_API_KEY", "")
base = os.environ.get("OPENAI_BASE_URL", "")
print("KEY_PREFIX:", key[:12] if key else "EMPTY", "len:", len(key))
print("BASE:", base)

body = json.dumps({
    "model": "gpt-4o-mini",
    "messages": [{"role": "user", "content": "say hi"}],
    "max_tokens": 10,
}).encode()
url = (base or "https://api.openai.com/v1") + "/chat/completions"
req = urllib.request.Request(url, data=body, method="POST",
                             headers={"Content-Type": "application/json",
                                      "Authorization": "Bearer " + key})
try:
    r = urllib.request.urlopen(req, timeout=30)
    print("STATUS:", r.status)
    print(r.read().decode()[:300])
except Exception as e:
    print("ERR:", str(e)[:300])
