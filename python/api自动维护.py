#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""点播接口自动维护：新源自动加入 / 死源自动停用 / 复活自动恢复。

流程：
1. 探活已停用接口，恢复的重新加入 api_list.json
2. 从供血源拉候选新接口（聚合仓库精选源 + 同类仓库 apilinks），
   名称未出现过的每轮最多加入 5 个，交给 tvbox_get_api.py 实测
3. 运行 tvbox_get_api.py 抓取
4. 按 SUMMARY.txt 结果计连续失败，>=3 次的接口移入停用区
   （产物文件保留最后一份好的，不删除）
"""
import io
import json
import os
import re
import subprocess
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CFG = os.path.join(REPO, "api_list.json")
STATE = os.path.join(REPO, "tvbox", "_api_state.json")
FAIL_LIMIT = 3
MAX_NEW_PER_RUN = 5

AGGREGATOR = "https://raw.githubusercontent.com/jovian-zhibai/tvbox-sync-config/main/config/sources.json"
APILINK_FEEDS = [
    "https://raw.githubusercontent.com/lubin776/tvbox-api-backup/main/apilinks.txt",
    "https://raw.githubusercontent.com/lubin776/get_tvbox_api/master/apilinks.txt",
    "https://raw.githubusercontent.com/zhenxinghw-code/tvbox/main/apilinks.txt",
    "https://raw.githubusercontent.com/zxsla/get_tvbox_api/master/apilinks.txt",
]
UA = {"User-Agent": "okhttp/3.15"}


def load_json(path, default):
    try:
        return json.load(io.open(path, encoding="utf-8"))
    except Exception:
        return default


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    io.open(path, "w", encoding="utf-8", newline="\n").write(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n")


def existing_names(cfg):
    names = {x[0] for x in cfg.get("API_LIST", []) if x}
    names |= set(cfg.get("API_MIRRORS", {}).keys())
    return names


def probe(urls):
    import requests
    for url in urls:
        try:
            r = requests.get(url, timeout=15, headers=UA, verify=False)
            text = r.text or ""
            if r.status_code == 200 and len(text) > 500 and (
                    "sites" in text or text.lstrip().startswith("{")):
                return True
        except Exception:
            pass
    return False


def candidates():
    """产出 (name, [urls]) 候选，聚合源优先。"""
    import requests
    try:
        r = requests.get(AGGREGATOR, timeout=20)
        if r.status_code == 200:
            for s in r.json().get("sources", []):
                if s.get("name") and s.get("urls"):
                    yield s["name"], list(s["urls"])
    except Exception as ex:
        print(f"[feed] 聚合源拉取失败，跳过: {ex}")
    for feed in APILINK_FEEDS:
        try:
            r = requests.get(feed, timeout=20)
            if r.status_code != 200:
                continue
            for line in r.text.splitlines():
                line = line.strip()
                if not line or line.startswith("#"):
                    continue
                parts = [p.strip() for p in line.split(",") if p.strip()]
                if len(parts) >= 2:
                    yield parts[0], parts[1:]
        except Exception as ex:
            print(f"[feed] 拉取 {feed} 失败，跳过: {ex}")


def main():
    import urllib3
    urllib3.disable_warnings()
    cfg = load_json(CFG, {"API_LIST": [], "API_MIRRORS": {}})
    cfg.setdefault("API_LIST", [])
    cfg.setdefault("API_MIRRORS", {})
    state = load_json(STATE, {"fails": {}, "disabled": {}})
    state.setdefault("fails", {})
    state.setdefault("disabled", {})
    changed = False

    # 1) 复活探活
    for name in list(state["disabled"].keys()):
        urls = state["disabled"][name]
        if probe(urls):
            cfg["API_MIRRORS"][name] = urls
            del state["disabled"][name]
            state["fails"][name] = 0
            changed = True
            print(f"[revive] {name} 已恢复，重新加入")
        else:
            print(f"[dead] {name} 仍不可用，保持停用")

    # 2) 新源加入（实测交给主脚本，失败计数兜底淘汰）
    known = existing_names(cfg) | set(state["disabled"].keys())
    added = 0
    for name, urls in candidates():
        if added >= MAX_NEW_PER_RUN:
            break
        if name in known:
            continue
        cfg["API_MIRRORS"][name] = urls
        known.add(name)
        added += 1
        changed = True
        print(f"[new] 新接口 {name} 已加入待实测")
    if changed:
        save_json(CFG, cfg)

    # 3) 抓取
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    rc = subprocess.call(
        [sys.executable, os.path.join(REPO, "python", "tvbox_get_api.py")]
        + sys.argv[1:],
        cwd=REPO, stdin=subprocess.DEVNULL, env=env)

    # 4) 连续失败停用
    summary_text = ""
    try:
        summary_text = io.open(os.path.join(REPO, "SUMMARY.txt"),
                               encoding="utf-8").read()
    except Exception:
        pass
    blocks = re.findall(r"\[(.+?)\].*?\n\s*状态:\s*(\S+)", summary_text, re.S)
    changed2 = False
    for name, status in blocks:
        if status in ("FAILED", "TIMEOUT"):
            state["fails"][name] = state["fails"].get(name, 0) + 1
            print(f"[fail] {name} 连续失败 {state['fails'][name]} 次")
            if state["fails"][name] >= FAIL_LIMIT:
                urls = []
                cfg["API_LIST"] = [x for x in cfg["API_LIST"]
                                   if not (x and x[0] == name) or urls.append(x[1])]
                urls += cfg["API_MIRRORS"].pop(name, [])
                if urls:
                    state["disabled"][name] = urls
                    changed2 = True
                    print(f"[disable] {name} 连续失败 {FAIL_LIMIT} 天，自动停用")
        else:
            state["fails"][name] = 0
    if changed2:
        save_json(CFG, cfg)
    save_json(STATE, state)
    sys.exit(rc)


if __name__ == "__main__":
    main()
