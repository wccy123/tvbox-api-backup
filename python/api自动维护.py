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

    # 5) 固定入口 box.json（粘性选优）+ 多仓清单 multi.json
    try:
        select_box()
    except Exception as ex:
        print(f"[box] 固定入口生成失败，跳过: {ex}")
    try:
        aggregate_live()
    except Exception as ex:
        print(f"[agg] 直播聚合失败，跳过: {ex}")
    sys.exit(rc)


BRAND = {"肥猫", "王二小", "老刘备", "小马", "饭太硬", "小盒子单仓", "刺桐娱乐"}
# 用户在自家电视上实测好用的源，钉为 box 首选；死了才切品牌源兜底
PREFERRED = ["嗷呜"]


def select_box():
    import glob
    import shutil
    from datetime import datetime, timezone, timedelta
    from urllib.parse import quote
    today = datetime.now(timezone(timedelta(hours=8))).strftime("%Y%m%d")
    fresh = set()
    try:
        for line in io.open(os.path.join(REPO, "list.txt"), encoding="utf-8"):
            parts = line.strip().split("|")
            if len(parts) >= 2 and parts[1] == today:
                fresh.add(parts[0])
    except Exception:
        pass
    cands = []
    for path in glob.glob(os.path.join(REPO, "tvbox", "*.json")):
        name = os.path.splitext(os.path.basename(path))[0]
        if name.startswith(("_", "海量")) or os.path.basename(path) not in fresh:
            continue
        try:
            data = json.load(io.open(path, encoding="utf-8"))
        except Exception:
            continue
        sites = len(data.get("sites", []))
        lives = len(data.get("lives", []))
        if sites < 20 or not data.get("spider"):
            continue
        # 品牌源优先：非品牌大包常带 App 白名单检测（如高天流云），
        # 站点再多也可能在电视上不兼容；无品牌源时才轮到它们
        score = sites + lives * 5 + (10000 if name in BRAND else 0)
        if name in PREFERRED:
            score += 20000 - PREFERRED.index(name) * 1000
        cands.append({"name": name, "path": path, "sites": sites,
                      "lives": lives, "score": score})
    if not cands:
        print("[box] 无合格候选，保留旧 box.json")
        return
    cands.sort(key=lambda c: -c["score"])
    best = cands[0]
    box_state_path = os.path.join(REPO, "tvbox", "_box_state.json")
    box_state = load_json(box_state_path, {})
    current = next((c for c in cands if c["name"] == box_state.get("current")), None)
    chosen = current if current and current["score"] >= 0.6 * best["score"] else best
    shutil.copyfile(chosen["path"], os.path.join(REPO, "box.json"))
    save_json(box_state_path, {"current": chosen["name"],
                               "sites": chosen["sites"], "lives": chosen["lives"],
                               "score": chosen["score"], "date": today})
    print(f"[box] 固定入口 -> {chosen['name']}（点播{chosen['sites']} 直播{chosen['lives']}）")

    # 直播固定入口 live.json：按直播组数选，首选/品牌优先，与点播独立切换
    live_cands = [c for c in cands if c["lives"] >= 1]
    if live_cands:
        def live_score(c):
            s = c["lives"] * 10 + (10000 if c["name"] in BRAND else 0)
            if c["name"] in PREFERRED:
                s += 20000 - PREFERRED.index(c["name"]) * 1000
            return s
        live_cands.sort(key=lambda c: -live_score(c))
        live_best = live_cands[0]
        live_current = next((c for c in live_cands
                             if c["name"] == box_state.get("live_current")), None)
        live_chosen = (live_current if live_current
                       and live_score(live_current) >= 0.6 * live_score(live_best)
                       else live_best)
        shutil.copyfile(live_chosen["path"], os.path.join(REPO, "live.json"))
        box_state = load_json(box_state_path, {})
        box_state["live_current"] = live_chosen["name"]
        box_state["live_groups"] = live_chosen["lives"]
        save_json(box_state_path, box_state)
        print(f"[live] 直播入口 -> {live_chosen['name']}（直播{live_chosen['lives']}组）")
    multi = {"urls": [{"url": f"tvbox/{quote(c['name'])}.json",
                       "name": c["name"]} for c in cands]}
    save_json(os.path.join(REPO, "multi.json"), multi)
    print(f"[box] 多仓清单 {len(cands)} 个源")


def aggregate_live():
    """直播聚合：合并各源直播清单(m3u/txt)+国外清单，去重后生成
    live_agg.m3u 与入口 agg.json。电视直连源站，无转发；
    国外测活会误杀国内台，故不做存活过滤，只去重限量。"""
    import glob
    import ssl
    import urllib.request
    ctx = ssl._create_unverified_context()

    def fetch(url):
        req = urllib.request.Request(url, headers={"User-Agent": "okhttp/3.15"})
        with urllib.request.urlopen(req, timeout=12, context=ctx) as r:
            return r.read().decode("utf-8", "ignore")

    # 收集清单地址：首选/品牌源排前面，同名台优先保留它们的线路
    def rank(path):
        name = os.path.splitext(os.path.basename(path))[0]
        if name in PREFERRED:
            return 0
        if name in BRAND:
            return 1
        return 2
    playlists = []  # (来源名, url)
    seen_url = set()
    for path in sorted(glob.glob(os.path.join(REPO, "tvbox", "*.json")), key=rank):
        name = os.path.splitext(os.path.basename(path))[0]
        if name.startswith("_"):
            continue
        try:
            data = json.load(io.open(path, encoding="utf-8"))
        except Exception:
            continue
        for live in data.get("lives", []):
            url = live.get("url", "")
            if (live.get("type") == 0 and url.startswith("http")
                    and "127.0.0.1" not in url and url not in seen_url):
                seen_url.add(url)
                playlists.append((name, url))

    channels = []          # (group, name, url)
    seen_pair = set()
    per_name = {}
    ok_lists = 0
    for src, url in playlists:
        try:
            text = fetch(url)
        except Exception:
            continue
        entries = []
        if "#EXTM3U" in text[:200] or "#EXTINF" in text:
            group, name = src, None
            for line in text.splitlines():
                line = line.strip()
                if line.startswith("#EXTINF"):
                    m = re.search(r'group-title="([^"]*)"', line)
                    group = (m.group(1).strip() if m and m.group(1).strip() else src)
                    name = line.rsplit(",", 1)[-1].strip()
                elif line.startswith("http") and name:
                    entries.append((group, name, line))
                    name = None
        else:  # txt 格式：分组,#genre# / 频道名,url
            group = src
            for line in text.splitlines():
                line = line.strip()
                if not line or "," not in line:
                    continue
                a, b = line.split(",", 1)
                if b.strip() == "#genre#":
                    group = a.strip() or src
                elif b.strip().startswith("http"):
                    entries.append((group, a.strip(), b.strip()))
        if entries:
            ok_lists += 1
        for group, name, u in entries:
            name = re.sub(r'\s+', '', name or '')
            name = re.sub(r'(?i)CCTV[-_]?(\d+)', r'CCTV\1', name)

            if any(k in group for k in ("IPV6", "IPv6", "car", "zonghe",
                    "原创", "一起看", "春晚", "列表更新", "轮播")):
                continue
            if not name or (name, u) in seen_pair:
                continue
            if per_name.get(name, 0) >= 3:   # 同名台最多 3 条线路
                continue
            seen_pair.add((name, u))
            per_name[name] = per_name.get(name, 0) + 1
            channels.append((group, name, u))
            if len(channels) >= 4000:
                break
        if len(channels) >= 4000:
            break


    # 并发测活：只保留能连上的线路（国外测活对国内台有误杀，
    # 故超时放宽、只剔明确失败；本地与云端结果可能略有差异）
    from concurrent.futures import ThreadPoolExecutor
    def alive(ch):
        group, name, u = ch
        try:
            req = urllib.request.Request(u, headers={
                "User-Agent": "okhttp/3.15", "Range": "bytes=0-1023"})
            with urllib.request.urlopen(req, timeout=4, context=ctx) as r:
                return r.status in (200, 206)
        except Exception:
            return False
    with ThreadPoolExecutor(max_workers=32) as ex:
        flags = list(ex.map(alive, channels))
    before = len(channels)
    channels = [c for c, f in zip(channels, flags) if f]
    print(f"[agg] 测活 {before} -> {len(channels)} 条存活")

    # 国外精选并入同一入口（一个链接看全部）：每组取前100测活
    foreign = []
    for label, pth in [("国外-新闻", "categories/news"), ("国外-美国", "countries/us"),
                       ("国外-英国", "countries/uk"), ("国外-日本", "countries/jp"),
                       ("国外-韩国", "countries/kr"), ("国外-体育", "categories/sports")]:
        try:
            text = fetch(f"https://iptv-org.github.io/iptv/{pth}.m3u")
        except Exception:
            continue
        name, cnt = None, 0
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("#EXTINF"):
                name = line.rsplit(",", 1)[-1].strip()
            elif line.startswith("http") and name and cnt < 100:
                if (name, line) not in seen_pair:
                    seen_pair.add((name, line))
                    foreign.append((label, name, line))
                    cnt += 1
                name = None
    if foreign:
        with ThreadPoolExecutor(max_workers=32) as ex:
            flags = list(ex.map(alive, foreign))
        kept = [c for c, f in zip(foreign, flags) if f]
        channels.extend(kept)
        print(f"[agg] 国外精选 {len(foreign)} -> {len(kept)} 条存活")

    # 管理面板配置（可选）：环境变量 PANEL_CONFIG_URL（Actions 机密）优先，
    # 否则读本地 panel_url.txt（已 gitignore，不进仓库）
    try:
        purl = os.environ.get("PANEL_CONFIG_URL", "").strip()
        if not purl:
            purl = io.open(os.path.join(REPO, "panel_url.txt"), encoding="utf-8").read().strip()
        if purl:
            cfg = json.loads(fetch(purl))
            bn = set(cfg.get("blacklist_names", []))
            bg = cfg.get("blacklist_groups", [])
            pin = cfg.get("pinned_groups", [])
            channels = [c for c in channels if c[1] not in bn
                        and not any(k in c[0] for k in bg)]
            if pin:
                channels.sort(key=lambda c: pin.index(c[0]) if c[0] in pin else 999)
            print(f"[agg] 面板配置已应用，剩余 {len(channels)} 条")
    except Exception as ex:
        print(f"[agg] 面板配置读取跳过: {ex}")
    if len(channels) < 100:
        print(f"[agg] 聚合频道过少({len(channels)})，保留旧清单")
        return
    out = ["#EXTM3U"]
    for group, name, u in channels:
        out.append(f'#EXTINF:-1 group-title="{group}",{name}')
        out.append(u)
    io.open(os.path.join(REPO, "live_agg.m3u"), "w",
            encoding="utf-8", newline="\n").write("\n".join(out) + "\n")
    save_json(os.path.join(REPO, "agg.json"),
              {"lives": [{"name": "聚合直播", "type": 0, "playerType": 2,
                          "url": "live_agg.m3u"}]})

    # 管理/状态页（静态，CF 托管）：统计 + 频道搜索，无控制功能
    import collections
    from datetime import datetime, timezone, timedelta
    groups = collections.Counter(g for g, n, u in channels)
    names = sorted({n for g, n, u in channels})
    now = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
    rows = "".join(f"<tr><td>{g}</td><td>{c}</td></tr>" for g, c in groups.most_common(30))
    html = ("<!DOCTYPE html><html lang=zh><head><meta charset=utf-8>"
            "<meta name=viewport content='width=device-width,initial-scale=1'>"
            "<title>直播聚合状态</title><style>body{font-family:sans-serif;margin:20px}"
            "table{border-collapse:collapse}td{border:1px solid #ccc;padding:4px 10px}"
            "input{font-size:16px;padding:6px;width:90%}</style></head><body>"
            f"<h2>直播聚合状态</h2><p>更新：{now}（北京时间）<br>"
            f"存活线路：{len(channels)} 条 / 频道：{len(names)} 个 / 分组：{len(groups)} 个<br>"
            "入口：agg.json（聚合）· live.json（嗷呜）· world.json（国外）· box.json（点播）</p>"
            f"<h3>主要分组</h3><table>{rows}</table>"
            "<h3>频道搜索</h3><input id=q placeholder='输入频道名' oninput='f()'>"
            "<div id=r></div><script>const N=" + json.dumps(names, ensure_ascii=False) +
            ";function f(){const q=document.getElementById('q').value;"
            "document.getElementById('r').innerHTML=N.filter(n=>n.includes(q)).slice(0,200).join('<br>')}"
            "</script></body></html>")
    io.open(os.path.join(REPO, "agg.html"), "w", encoding="utf-8").write(html)
    print(f"[agg] 直播聚合 {ok_lists} 份清单 -> {len(channels)} 条频道线路")


if __name__ == "__main__":
    main()
