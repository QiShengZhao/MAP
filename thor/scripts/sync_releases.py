#!/usr/bin/env python3
"""桌面端安装包同步：GitHub Release → MinIO（官网同源下载）。

仓库为私有，访客无法直连 GitHub Release 下载；本脚本把最新 Release 的
安装包镜像到 MinIO `releases/` 前缀，官网 /latest-release 与 /releases/{name}
路由直接从 MinIO 分发。

用法（两步）:
  # 1) 本机拉取最新 release 安装包（需 GitHub token，支持私有仓库）
  GITHUB_TOKEN=xxx python backend/scripts/sync_releases.py fetch --out /tmp/map_release

  # 2) 推入 MinIO（在 api 容器内执行，或本地配置 S3_* 环境变量）
  docker compose exec -T api python /srv/backend/scripts/sync_releases.py push --dir /tmp/map_release
"""
import argparse
import json
import os
import sys
from pathlib import Path

REPO = "QiShengZhao/MAP"
GH_API = f"https://api.github.com/repos/{REPO}"


def fetch(out_dir: str) -> None:
    import httpx

    token = os.environ.get("GITHUB_TOKEN", "")
    headers = {"Accept": "application/vnd.github+json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)

    # 注意：/releases/latest 不含 prerelease，本项目 release 均为 prerelease，
    # 因此取列表中第一个非 draft 的 release。
    with httpx.Client(timeout=30, headers=headers, follow_redirects=True) as cli:
        r = cli.get(f"{GH_API}/releases", params={"per_page": 10})
        r.raise_for_status()
        rel = next((x for x in r.json() if not x.get("draft")), None)
        if not rel:
            sys.exit("没有可用的 release")
        tag = rel["tag_name"]
        assets = [a for a in rel["assets"]
                  if not a["name"].endswith((".blockmap", ".json"))]
        print(f"release {tag}: {len(assets)} 个安装包")
        manifest_assets = []
        for a in assets:
            dest = out / a["name"]
            print(f"  下载 {a['name']} ({a['size'] // 1048576}MB) ...")
            with cli.stream("GET", a["url"],
                            headers={**headers,
                                     "Accept": "application/octet-stream"}) as s:
                s.raise_for_status()
                with open(dest, "wb") as f:
                    for chunk in s.iter_bytes(1 << 20):
                        f.write(chunk)
            manifest_assets.append({"name": a["name"], "size": dest.stat().st_size})
    manifest = {"tag": tag, "assets": manifest_assets}
    (out / "latest.json").write_text(json.dumps(manifest, ensure_ascii=False))
    print(f"完成: {out}（latest.json 已生成，共 {len(manifest_assets)} 个文件）")


def push(dir_path: str) -> None:
    import asyncio

    from thor_platform.object_storage import object_storage

    src = Path(dir_path)
    manifest_file = src / "latest.json"
    if not manifest_file.is_file():
        sys.exit(f"{manifest_file} 不存在，请先执行 fetch")
    manifest = json.loads(manifest_file.read_text())

    async def main():
        await object_storage.ensure_bucket()
        for a in manifest["assets"]:
            p = src / a["name"]
            if not p.is_file():
                sys.exit(f"缺少文件: {p}")
            print(f"  上传 releases/{a['name']} ({a['size'] // 1048576}MB) ...")
            await object_storage.put(f"releases/{a['name']}", p.read_bytes(),
                                     "application/octet-stream")
        await object_storage.put("releases/latest.json",
                                 json.dumps(manifest).encode(), "application/json")
        print(f"完成: release {manifest['tag']} 已镜像到 MinIO releases/ 前缀")

    asyncio.run(main())


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p_fetch = sub.add_parser("fetch", help="从 GitHub 拉取最新 release 安装包")
    p_fetch.add_argument("--out", default="/tmp/map_release")
    p_push = sub.add_parser("push", help="把本地目录推入 MinIO")
    p_push.add_argument("--dir", default="/tmp/map_release")
    args = ap.parse_args()
    if args.cmd == "fetch":
        fetch(args.out)
    else:
        push(args.dir)
