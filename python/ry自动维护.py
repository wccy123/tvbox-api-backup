#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ry 自动维护：上游新源自动加入、死源自动停用、停用源自动复活。

流程：
1. 读 rylinks.txt（启用/停用两类）
2. 探停用源：能下载且是 JSON -> 恢复启用
3. 拉上游 lubin776/tvbox-api-backup 的 rylinks.txt：本地没有的新源，
   验证能下载且是 JSON -> 加入启用列表
4. 运行 ry下载器.py 下载全部启用源
5. 按 _summary.json 结果记连续失败次数（ry/_state.json），
   连续失败 >=3 天的源自动注释停用（包文件保留最后一次好的）
"""
import io
import json
import os
import subprocess
import sys
import importlib.util

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LINKS = os.path.join(REPO, "rylinks.txt")
STATE = os.path.join(REPO, "ry", "_state.json")
UPSTREAM = "https://raw.githubusercontent.com/lubin776/tvbox-api-backup/main/rylinks.txt"
FAIL_LIMIT = 3

# 载入下载器模块复用抓取/解析
spec = importlib.util.spec_from_file_location(
    "rydl", os.path.join(REPO, "python", "ry下载器.py"))
rydl = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rydl)


def parse_line(line):
    s = line.strip()
    enabled = True
    if s.startswith("#"):
        enabled = False
        s = s.lstrip("#").strip()
    if not s or "," not in s:
        return None
    name, url = [x.strip() for x in s.split(",", 1)]
    if not url.startswith("http"):
        return None
    return {"name": name, "url": url, "enabled": enabled, "raw": line}


def read_links():
    entries, others = [], []
    for line in io.open(LINKS, encoding="utf-8").read().splitlines():
        e = parse_line(line)
        if e:
            entries.append(e)
        else:
            others.append(line)
    return entries, others


def write_links(entries, others):
    head = [l for l in others if l.strip().startswith("#")][:2]
    lines = head + [""]
    for e in entries:
        prefix = "" if e["enabled"] else "# "
        lines.append(f"{prefix}{e['name']}, {e['url']}")
    io.open(LINKS, "w", encoding="utf-8", newline="\n").write("\n".join(lines) + "\n")


def probe(url):
    try:
        raw, ua, used = rydl.fetch_with_fallback(url)
        text, ok = rydl.parse_text(raw)
        return ok
    except Exception:
        return False


def main():
    entries, others = read_links()
    known = {e["url"] for e in entries}
    changed = False

    # 1) 停用源复活探活
    for e in entries:
        if not e["enabled"]:
            if probe(e["url"]):
                e["enabled"] = True
                changed = True
                print(f"[revive] {e['name']} 已恢复，重新启用")
            else:
                print(f"[dead] {e['name']} 仍不可用，保持停用")

    # 2) 上游新源
    try:
        import requests
        r = requests.get(UPSTREAM, timeout=20)
        if r.status_code == 200:
            for line in r.text.splitlines():
                e = parse_line(line)
                if e and e["url"] not in known:
                    if probe(e["url"]):
                        e["enabled"] = True
                        entries.append(e)
                        known.add(e["url"])
                        changed = True
                        print(f"[new] 上游新源 {e['name']} 验证通过，已加入")
                    else:
                        print(f"[new-skip] 上游新源 {e['name']} 验证失败，不加入")
    except Exception as ex:
        print(f"[upstream] 拉取上游列表失败，跳过: {ex}")

    if changed:
        write_links(entries, others)

    # 3) 下载
    rc = subprocess.call([sys.executable, os.path.join(REPO, "python", "ry下载器.py")],
                         cwd=REPO)

    # 4) 连续失败自动停用
    try:
        summary = json.load(io.open(os.path.join(REPO, "ry", "_summary.json"),
                                    encoding="utf-8"))
    except Exception:
        summary = {"items": []}
    state = {}
    if os.path.exists(STATE):
        try:
            state = json.load(io.open(STATE, encoding="utf-8"))
        except Exception:
            state = {}
    by_url = {e["url"]: e for e in entries}
    changed2 = False
    for item in summary.get("items", []):
        url = item.get("url")
        if item.get("ok"):
            state[url] = 0
        else:
            state[url] = state.get(url, 0) + 1
            print(f"[fail] {item.get('name')} 连续失败 {state[url]} 次")
            if state[url] >= FAIL_LIMIT and url in by_url and by_url[url]["enabled"]:
                by_url[url]["enabled"] = False
                changed2 = True
                print(f"[disable] {item.get('name')} 连续失败 {FAIL_LIMIT} 天，自动停用")
    os.makedirs(os.path.dirname(STATE), exist_ok=True)
    io.open(STATE, "w", encoding="utf-8", newline="\n").write(
        json.dumps(state, ensure_ascii=False, indent=2))
    if changed2:
        write_links(entries, others)
    sys.exit(rc)


if __name__ == "__main__":
    main()
