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
FEEDS = [
    "https://raw.githubusercontent.com/lubin776/tvbox-api-backup/main/rylinks.txt",
    "https://raw.githubusercontent.com/lubin776/get_tvbox_api/master/rylinks.txt",
    "https://raw.githubusercontent.com/zhenxinghw-code/tvbox/main/rylinks.txt",
    "https://raw.githubusercontent.com/zxsla/get_tvbox_api/master/rylinks.txt",
]
MAX_NEW_PER_RUN = 5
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

    # 2) 多供血源新源（每轮最多加 MAX_NEW_PER_RUN 个，防灌水）
    import requests
    names = {e["name"] for e in entries}
    added = 0
    for feed in FEEDS:
        if added >= MAX_NEW_PER_RUN:
            break
        try:
            r = requests.get(feed, timeout=20)
            if r.status_code != 200:
                print(f"[feed] {feed} HTTP {r.status_code}，跳过")
                continue
            for line in r.text.splitlines():
                if added >= MAX_NEW_PER_RUN:
                    break
                e = parse_line(line)
                if e and e["url"] not in known:
                    if probe(e["url"]):
                        if e["name"] in names:
                            e["name"] = e["name"] + "-" + feed.split("/")[3]
                        e["enabled"] = True
                        entries.append(e)
                        known.add(e["url"])
                        names.add(e["name"])
                        changed = True
                        added += 1
                        print(f"[new] 新源 {e['name']} 验证通过，已加入（来自 {feed.split('/')[3]}）")
                    else:
                        print(f"[new-skip] 新源 {e['name']} 验证失败，不加入")
        except Exception as ex:
            print(f"[feed] 拉取 {feed} 失败，跳过: {ex}")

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

    # 5) 同步网页下载面板 config.json downloadSources（只列启用中的源）
    try:
        cfg_path = os.path.join(REPO, "config.json")
        cfg = json.load(io.open(cfg_path, encoding="utf-8"))
        old = {d.get("url"): d for d in cfg.get("downloadSources", [])}
        new_sources = []
        for e in entries:
            if not e["enabled"]:
                continue
            url = f"ry/{e['name']}.json"
            prev = old.get(url, {})
            new_sources.append({
                "name": prev.get("name", e["name"]),
                "url": url,
                "icon": prev.get("icon", "📦"),
                "description": prev.get("description", ""),
            })
        if new_sources != cfg.get("downloadSources"):
            cfg["downloadSources"] = new_sources
            io.open(cfg_path, "w", encoding="utf-8", newline="\n").write(
                json.dumps(cfg, ensure_ascii=False, indent=2) + "\n")
            print(f"[panel] 下载面板已同步：{len(new_sources)} 个源")
    except Exception as ex:
        print(f"[panel] 同步下载面板失败，跳过: {ex}")
    sys.exit(rc)


if __name__ == "__main__":
    main()
