"""一次性开通 WorkBuddy 专属平台管理员账号（幂等，可重复执行）。

流程：
1. 注册 workbuddy@map-ops.dev（已存在则跳过）
2. 用现有平台管理员登录，授予其 padm 权限
3. 将凭证写入 workbuddy/.env（wb_admin.py 自动加载）

用法：python scripts/setup_workbuddy_account.py
"""
import os
import secrets
import string
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402

BASE = os.environ.get("BULK_BASE_URL",
                      "https://www.cabvqfg.kdns.fr").rstrip("/")
WB_EMAIL = "workbuddy@map-ops.dev"
ADMIN_EMAIL = os.environ.get("ADMIN_EMAIL", "3422878391@qq.com")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "zqs123558")
ENV_OUT = Path(__file__).resolve().parents[1] / "workbuddy" / ".env"


def gen_password() -> str:
    alphabet = string.ascii_letters + string.digits + "!@#$%"
    while True:
        pw = "".join(secrets.choice(alphabet) for _ in range(16))
        if (any(c.isupper() for c in pw) and any(c.isdigit() for c in pw)
                and any(c in "!@#$%" for c in pw)):
            return pw


def main() -> None:
    c = httpx.Client(timeout=30)

    # 复用已写入的密码，保证幂等；首次则生成新密码
    wb_password = ""
    if ENV_OUT.exists():
        for line in ENV_OUT.read_text().splitlines():
            if line.startswith("WB_PASSWORD="):
                wb_password = line.split("=", 1)[1].strip()
    if not wb_password:
        wb_password = gen_password()

    # 1) 注册（幂等）
    r = c.post(f"{BASE}/v1/auth/register", json={
        "email": WB_EMAIL, "password": wb_password,
        "tenant_name": "workbuddy", "display_name": "WorkBuddy Bot"})
    if r.status_code == 409:
        print("account already registered, reuse existing password")
    elif r.status_code >= 400:
        raise SystemExit(f"register failed: {r.status_code} {r.text}")
    else:
        print(f"registered: {WB_EMAIL}")

    # 2) 管理员登录并授权 padm
    r = c.post(f"{BASE}/v1/auth/login",
               json={"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD})
    r.raise_for_status()
    admin_headers = {"Authorization": f"Bearer {r.json()['access_token']}"}
    users = c.get(f"{BASE}/v1/platform/users", headers=admin_headers).json()
    target = next((u for u in users.get("users", [])
                   if u["email"] == WB_EMAIL), None)
    if not target:
        raise SystemExit("workbuddy user not found after register")
    if target.get("is_platform_admin"):
        print("already platform admin")
    else:
        r = c.put(f"{BASE}/v1/platform/users/{target['id']}/platform-admin",
                  headers=admin_headers, json={"grant": True})
        if r.status_code >= 400:
            raise SystemExit(f"grant failed: {r.status_code} {r.text}")
        print("granted platform admin")

    # 3) 写凭证文件
    ENV_OUT.write_text(
        "# WorkBuddy 专属平台管理员凭证（勿提交 git）\n"
        f"WB_BASE_URL={BASE}\n"
        f"WB_EMAIL={WB_EMAIL}\n"
        f"WB_PASSWORD=***\n", encoding="utf-8")
    print(f"credentials written to {ENV_OUT}")

    # 4) 验证：用新账号登录并调总览接口
    r = c.post(f"{BASE}/v1/auth/login",
               json={"email": WB_EMAIL, "password": wb_password})
    r.raise_for_status()
    r = c.get(f"{BASE}/v1/platform/overview",
              headers={"Authorization": f"Bearer {r.json()['access_token']}"})
    if r.status_code != 200:
        raise SystemExit(f"verify failed: {r.status_code} {r.text}")
    ov = r.json()
    print(f"verified OK: tenants={ov.get('tenants')}, "
          f"users={ov.get('users')}, products ready to operate")


if __name__ == "__main__":
    main()
