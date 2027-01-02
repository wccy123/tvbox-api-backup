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

# ---- 直播聚合源质量（2026-12-27）----
# 直播间转播域名：探活只能验能不能播、快不快，验不了播的是不是这个台
# （2026-12-26 CCTV2 第一线是 bdstatic/liveshow 转播流，内容与台名无关
# 却因速度快排第一）。这类域名整批不进候选，不靠速度竞争。
RELAY_HOST_MARKERS = ("bdstatic", "liveshow")
# 单条标错源（域名整体可用、仅某条内容与台名无关，用户实测确认）：
# cmsrict 的 G_CCTV-2-HQ 播的不是 CCTV2（2026-12-27 电视实测，
# 同域名其他央视台未见异常），只排除这一条 URL 模式。
BAD_URL_MARKERS = ("g_cctv-2-hq",)
# 运营商/官方源排序加权：同名台按 速度×权重 排第一线，权重只做
# 小幅倾斜（最高 +25%），防“快但内容错/来路杂”压过运营商真线路，
# 又不至于把明显慢的线顶到第一造成卡顿。
HOST_WEIGHTS = (("txiptv", 1.25), ("miguvideo", 1.20), (".migu", 1.20),
                ("cctv", 1.15), ("cmcc", 1.15), ("chinaunicom", 1.15),
                ("chinatelecom", 1.15), ("189.cn", 1.15))
# 本地河南测速版保护期：云端每日版是国外视角测速，覆盖本地版会变卡
# （2026-12-26 实证）。本地运行写 agg_meta.json 标记，云端在保护期内
# 不覆盖 live_agg.m3u；过期后云端恢复每日生成，清单不会无限变旧。
LOCAL_AGG_PROTECT_HOURS = 36
# 测活并发（2027-01-01 提速：32->64）。测活绝大部分时间在等死源
# 超时/慢源回数据，属等待型负载，加并发近线性缩短；代价是同主机
# 并发命中变多、速度测量受带宽争抢影响变大，排序只作相对参考。
PROBE_WORKERS = 64


def _host_of(url):
    from urllib.parse import urlsplit
    return (urlsplit(url).hostname or "").lower()


def is_relay_url(url):
    """直播间转播域名判定（内容与台名无关，整批排除）。"""
    h = _host_of(url)
    u = (url or "").lower()
    return (any(m in h for m in RELAY_HOST_MARKERS)
            or any(m in u for m in BAD_URL_MARKERS))


def host_weight(url):
    """运营商/官方源排序权重，普通源为 1.0。"""
    h = _host_of(url)
    for marker, w in HOST_WEIGHTS:
        if marker in h:
            return w
    return 1.0


def _probe_no_retry(exc):
    """测活换 UA 重试无意义的失败：超时/DNS 失败/连接拒绝与 UA
    无关，换第二组头只会再等一遍（死源原最长 2x4s，现 4s）。
    防盗链拒绝是 HTTP 状态码（如 403），不在此列，仍走重试。"""
    import socket
    reason = getattr(exc, "reason", exc)
    return isinstance(reason, (socket.timeout, TimeoutError,
                               socket.gaierror, ConnectionRefusedError))


def agg_origin():
    """本次聚合的运行环境：GitHub Actions=云端，其余=本地。"""
    return "cloud" if os.environ.get("GITHUB_ACTIONS") == "true" else "local"


def local_agg_fresh(meta, now_ts):
    """仓库现有清单是否为保护期内的本地版（云端据此决定不覆盖）。"""
    try:
        return (meta.get("origin") == "local"
                and 0 <= now_ts - float(meta.get("generated_at_ts", 0))
                < LOCAL_AGG_PROTECT_HOURS * 3600)
    except Exception:
        return False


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
    # 聚合直播注入 box.json 直播列表首位：电视只填 box.json 也能看 agg
    try:
        _box = load_json(os.path.join(REPO, "box.json"), {})
        _lives = [l for l in _box.get("lives", []) if "live_agg.m3u" not in (l.get("url") or "")]
        _box["lives"] = [{"name": "聚合直播", "type": 0, "playerType": 2,
                          "url": "https://tvbox-api-backup-3gj.pages.dev/live_agg.m3u"}] + _lives
        save_json(os.path.join(REPO, "box.json"), _box)
    except Exception as ex:
        print(f"[box] 聚合直播注入跳过: {ex}")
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
        # 聚合直播注入 live.json 直播列表首位（同 box.json，绝对地址）
        try:
            _live = load_json(os.path.join(REPO, "live.json"), {})
            _llives = [l for l in _live.get("lives", []) if "live_agg.m3u" not in (l.get("url") or "")]
            _live["lives"] = [{"name": "聚合直播", "type": 0, "playerType": 2,
                              "url": "https://tvbox-api-backup-3gj.pages.dev/live_agg.m3u"}] + _llives
            save_json(os.path.join(REPO, "live.json"), _live)
        except Exception as ex:
            print(f"[live] 聚合直播注入跳过: {ex}")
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
    import time
    import urllib.request
    # 云端不覆盖保护期内的本地河南测速版（国外视角测速排序本地会卡）
    if agg_origin() == "cloud":
        _meta = load_json(os.path.join(REPO, "agg_meta.json"), {})
        if local_agg_fresh(_meta, time.time()):
            print(f"[agg] 本地版在 {LOCAL_AGG_PROTECT_HOURS}h 保护期内，"
                  "云端本轮不覆盖 live_agg.m3u")
            return
    ctx = ssl._create_unverified_context()

    def fetch(url, timeout=12):
        req = urllib.request.Request(url, headers={"User-Agent": "okhttp/3.15"})
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as r:
            # 限读 8MB：防慢源细流挂死整轮聚合（清单远小于此）
            return r.read(8_000_000).decode("utf-8", "ignore")

    # 收集清单地址：首选/品牌源排前面，同名台优先保留它们的线路
    def rank(path):
        name = os.path.splitext(os.path.basename(path))[0]
        if name in PREFERRED:
            return 0
        if name in BRAND:
            return 1
        return 2
    playlists = [  # 规范维护清单优先，补央视/卫视真线路
        # 股市财经专组来源放最前防候选上限截断，只收白名单台
        ("finance-suxuang", "https://raw.githubusercontent.com/suxuang/myIPTV/main/ipv4.m3u"),
        ("finance-migu", "https://raw.githubusercontent.com/mavin521/syiptv/main/migu.m3u"),
        ("bestfan-cctv", "https://raw.githubusercontent.com/best-fan/iptv-sources/master/cn_cctv.m3u8"),
        ("bestfan-province", "https://raw.githubusercontent.com/best-fan/iptv-sources/master/cn_province.m3u8"),
        ("bestfan-all", "https://raw.githubusercontent.com/best-fan/iptv-sources/master/cn_all.m3u8"),
        ("guovin", "https://raw.githubusercontent.com/Guovin/iptv-api/gd/output/result.m3u"),
        ("vbskycn", "https://raw.githubusercontent.com/vbskycn/iptv/master/tv/iptv4.m3u"),
        ("kimentanm", "https://raw.githubusercontent.com/Kimentanm/aptv/master/m3u/iptv.m3u"),
    ]
    FINANCE_NAMES = ("第一财经", "东方财经", "证券资讯", "财富天下",
                     "深圳财经生活", "广东经济科教", "湖北经视")
    seen_url = {u for _, u in playlists}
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

    _t_start = time.time()
    def _stage(msg):
        print(f"[agg] {msg}（已耗时 {time.time()-_t_start:.0f}s）", flush=True)
    _stage(f"阶段1/4 收集直播清单，共 {len(playlists)} 份待拉取")
    # 清单并发拉取（2027-01-01 提速：原串行，死清单每份等满 12s
    # 超时）；拉完仍按原顺序逐份处理，候选顺序/每台上限/4000 截断
    # 结果与串行版一致，只是死清单的等待互相重叠。
    from concurrent.futures import ThreadPoolExecutor as _FetchPool
    from concurrent.futures import as_completed as _fetch_done
    _texts = [None] * len(playlists)
    _fetched = 0
    with _FetchPool(max_workers=16) as _pool:
        _futs = {_pool.submit(fetch, u): i
                 for i, (_, u) in enumerate(playlists)}
        for _fut in _fetch_done(_futs):
            try:
                _texts[_futs[_fut]] = _fut.result()
            except Exception:
                pass
            _fetched += 1
            if _fetched % 10 == 0 or _fetched == len(playlists):
                _stage(f"收集清单拉取 {_fetched}/{len(playlists)}"
                       f"（{100*_fetched//len(playlists)}%）")
    channels = []          # (group, name, url)
    seen_pair = set()
    per_name = {}
    ok_lists = 0
    for _pi, (src, url) in enumerate(playlists, 1):
        text = _texts[_pi - 1]
        if text is None:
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
        def _prio(e):
            g0, n0 = e[0], e[1]
            if any(k in g0 for k in ("小马音乐", "DJ音乐", "歌星金曲", "斗鱼", "虎牙")):
                return 9
            if re.match(r'(?i)CCTV[-_]?\d', n0) or "卫视" in n0 or n0.startswith(("河南", "郑州", "凤凰")) \
                    or any(k in n0 for k in ("第一财经", "东方财经", "证券资讯", "财富天下", "深圳财经生活", "广东经济科教", "湖北经视")):
                return 0
            return 1
        if src.startswith("finance-"):
            entries = [e for e in entries
                       if any(k in re.sub(r'\s+', '', e[1]) for k in FINANCE_NAMES)]
        entries.sort(key=_prio)
        _group_cnt = {}
        for group, name, u in entries:
            if _prio((group, name, u)) >= 9:
                continue
            if _group_cnt.get(group, 0) >= 250:
                continue
            _group_cnt[group] = _group_cnt.get(group, 0) + 1
            name = re.sub(r'\s+', '', name or '')
            name = re.sub(r'(?i)CCTV[-_]?(\d+)', r'CCTV\1', name)

            if any(k in group for k in ("IPV6", "IPv6", "car", "zonghe",
                    "原创", "一起看", "春晚", "列表更新", "轮播")):
                continue
            if not name or (name, u) in seen_pair:
                continue
            if is_relay_url(u):  # 直播间转播：内容与台名无关，不进候选
                continue
            # 候选放宽到10，测活后按速度×来源权重+多样性取3；
            # 河南本地/股市财经台候选放宽到14，加深这两组的可选线路
            _cap = 14 if (name.startswith(("河南", "郑州"))
                          or any(k in name for k in FINANCE_NAMES)) else 10
            if per_name.get(name, 0) >= _cap:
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
        # 分段级测活：拉 m3u8 -> 跟变体 -> 拉首个分片 64KB，
        # 只探到清单头不算活（电视转圈多因分片拉不到/防盗链）
        group, name, u = ch
        try:
            from urllib.parse import urljoin
            def _get(url, rng=None):
                last = None
                for h in ({"User-Agent": "okhttp/3.15"},
                          {"User-Agent": "Mozilla/5.0 (Linux; Android 12) AppleWebKit/537.36",
                           "Referer": "https://www.cctv.com/"}):
                    if rng: h = dict(h, Range=rng)
                    try:
                        req = urllib.request.Request(url, headers=h)
                        with urllib.request.urlopen(req, timeout=4, context=ctx) as r:
                            return r.status, r.read(262144)
                    except Exception as e:
                        # 超时/DNS/拒绝与 UA 无关，不换头重试（死源
                        # 最长等待 8s->4s）；403 等防盗链拒绝仍重试。
                        # timeout=4 是单次连接/读空闲超时而非总时长，
                        # 再缩短省时有限（并发64下每条只省约1/64），
                        # 却会误杀慢源与云端国外视角，故保持 4s。
                        if _probe_no_retry(e):
                            raise
                        last = e
                raise last
            if ".m3u8" in u:
                _, d = _get(u)
                lines = [l.strip() for l in d.decode("utf-8", "ignore").splitlines()
                         if l.strip() and not l.startswith("#")]
                if not lines: return False
                seg = urljoin(u, lines[0])
                if ".m3u8" in seg:
                    _, d = _get(seg)
                    lines = [l.strip() for l in d.decode("utf-8", "ignore").splitlines()
                             if l.strip() and not l.startswith("#")]
                    if not lines: return False
                    seg = urljoin(seg, lines[0])
                import time as _t; _t0 = _t.time()
                st, data = _get(seg, "bytes=0-262143")
                if st in (200, 206) and len(data) > 8192:
                    return len(data) / max(_t.time() - _t0, 0.01) / 1024  # KB/s
                return 0
            import time as _t; _t0 = _t.time()
            st, data = _get(u, "bytes=0-262143")
            if st in (200, 206) and len(data) > 8192:
                return len(data) / max(_t.time() - _t0, 0.01) / 1024
            return 0
        except Exception:
            return 0
    speed = {}
    def _probe(items, label, workers=None):
        from concurrent.futures import as_completed
        # 同一 URL 挂多个台名时只测一次，结果映射回全部条目，
        # 返回顺序与 items 一一对应，结果逻辑不变
        uniq = {}
        for ch in items:
            uniq.setdefault(ch[2], ch)
        uitems = list(uniq.values())
        total = len(uitems); flags = [0]*total; done = 0; ok = 0; t0 = time.time(); last = 0
        _w = workers or PROBE_WORKERS
        _stage(f"{label}开始：共 {len(items)} 条（去重后 {total} 个URL），并发{_w}")
        with ThreadPoolExecutor(max_workers=_w) as ex:
            futs = {ex.submit(alive, ch): i for i, ch in enumerate(uitems)}
            for fut in as_completed(futs):
                i = futs[fut]
                try: flags[i] = fut.result()
                except Exception: flags[i] = 0
                done += 1; ok += 1 if flags[i] else 0
                now = time.time()
                if done == total or now - last >= 5:
                    last = now; el = now - t0
                    eta = el/done*(total-done) if done else 0
                    print(f"[agg] {label} {100*done//max(total,1)}% 已测 {done}/{total} 存活 {ok} 耗时 {el:.0f}s 预计剩余 {eta:.0f}s", flush=True)
        by_url = {ch[2]: f for ch, f in zip(uitems, flags)}
        return [by_url[ch[2]] for ch in items]
    _stage(f"阶段2/4 国内线路测活，候选 {len(channels)} 条")
    flags = _probe(channels, "测活")
    before = len(channels)
    for c, f in zip(channels, flags):
        if f: speed[(c[1], c[2])] = f
    channels = [c for c, f in zip(channels, flags) if f]
    print(f"[agg] 测活 {before} -> {len(channels)} 条存活")

    # 通用 m3u 解析（国外/成人/追加组共用）：返回 [(group,name,url)]
    def _parse_m3u(text, group):
        out, _n = [], None
        for _line in text.splitlines():
            _line = _line.strip()
            if _line.startswith("#EXTINF"):
                _n = _line.rsplit(",", 1)[-1].strip()
            elif _line.startswith("http") and _n:
                out.append((group, _n, _line)); _n = None
        return out

    # 国外精选并入同一入口（一个链接看全部）：每组取前100测活。
    # 源拉取失败时用现有 live_agg.m3u 同组线路兜底再测活，防一轮
    # 源站故障把国外组整组刷没（2027-01-02 iptv-org.github.io
    # 握手超时实测）。
    _old_foreign = {}
    try:
        _og, _on = None, None
        for _line in io.open(os.path.join(REPO, "live_agg.m3u"),
                             encoding="utf-8"):
            _line = _line.strip()
            if _line.startswith("#EXTINF"):
                _m = re.search(r'group-title="([^"]*)"', _line)
                _og = _m.group(1) if _m else None
                _on = _line.rsplit(",", 1)[-1].strip()
            elif _line.startswith("http") and _og and _og.startswith("国外-"):
                _old_foreign.setdefault(_og, []).append((_og, _on, _line))
    except Exception:
        pass
    foreign = []
    for label, pth in [("国外-新闻", "categories/news"), ("国外-美国", "countries/us"),
                       ("国外-英国", "countries/uk"), ("国外-日本", "countries/jp"),
                       ("国外-韩国", "countries/kr"), ("国外-体育", "categories/sports")]:
        try:
            _cands = _parse_m3u(fetch(f"https://iptv-org.github.io/iptv/{pth}.m3u",
                                      timeout=10), label)[:100]
        except Exception as _ex:
            _cands = _old_foreign.get(label, [])
            print(f"[agg] {label} 源拉取失败({_ex})，旧清单兜底 {len(_cands)} 条")
        for _c in _cands:
            if (_c[1], _c[2]) not in seen_pair:
                seen_pair.add((_c[1], _c[2]))
                foreign.append(_c)
    if foreign:
        _stage(f"阶段3/4 国外精选测活，候选 {len(foreign)} 条")
        flags = _probe(foreign, "国外测活")
        for c, f in zip(foreign, flags):
            if f: speed[(c[1], c[2])] = f
        kept = [c for c, f in zip(foreign, flags) if f]
        channels.extend(kept)
        print(f"[agg] 国外精选 {len(foreign)} -> {len(kept)} 条存活")

    def _panel_upload(path, m3u):
        _purl = os.environ.get("PANEL_CONFIG_URL", "").strip()
        if not _purl:
            _purl = io.open(os.path.join(REPO, "panel_url.txt"),
                            encoding="utf-8").read().strip()
        _key = os.environ.get("ADULT_UPLOAD_KEY", "").strip()
        if not _key:
            _key = io.open(os.path.join(REPO, "adult_upload_key.txt"),
                           encoding="utf-8").read().strip()
        _base = _purl.rsplit("/config", 1)[0]
        _req = urllib.request.Request(_base + path,
            data=m3u.encode("utf-8"), method="POST",
            headers={"x-upload-key": _key, "content-type": "text/plain",
                     "User-Agent": "okhttp/3.15"})
        with urllib.request.urlopen(_req, timeout=15, context=ctx) as _r:
            return _r.status

    # 成人专区（专用令牌链接）：单独测活生成，不进主清单/agg.json；
    # 产物 POST 到面板 Worker 存 KV，电视带令牌访问 /adult。
    # iptv-org xxx 分类已空，用公开成人源 adultiptv（25 条，含
    # Asian；2027-01-02 再找日本/韩国成人专源无可用公开源）。
    # 拉取/测活全灭时不上传，保留 KV 旧清单。
    try:
        _adult = _parse_m3u(fetch(
            "https://raw.githubusercontent.com/iptvjs/iptvjs.github.io/main/adultiptv_all.m3u"),
            "成人专区")
        if _adult:
            _aflags = _probe(_adult, "成人专区测活")
            _apairs = sorted([(f, c) for c, f in zip(_adult, _aflags) if f],
                             key=lambda x: -x[0])
            _akept = [c for _, c in _apairs]
            _asp = [f for f, _ in _apairs]
            print(f"[agg] 成人专区 {len(_adult)} -> {len(_akept)} 条存活"
                  + (f"，速度KB/s 最慢{min(_asp):.0f}/中位{sorted(_asp)[len(_asp)//2]:.0f}/最快{max(_asp):.0f}"
                     if _asp else ""))
            if _akept:
                _m3u = "#EXTM3U\n" + "".join(
                    f'#EXTINF:-1 group-title="{g}",{n}\n{u}\n' for g, n, u in _akept)
                print(f"[agg] 成人专区已上传面板 KV: {_panel_upload('/adult-upload', _m3u)}")
    except Exception as _ex:
        print(f"[agg] 成人专区跳过（保留 KV 旧清单）: {_ex}")

    # 追加方向组（日本/韩国/电影）：中性组名国外-精选2/3/4，POST
    # 面板 KV extra_m3u，与成人组共用令牌+显隐开关（3 小时自动关）。
    # 2027-01-02 扩源修复：旧版只取 iptv-org 前 100/200 条且剔除
    # 主清单存活线，剩下的恰是主清单已测死的线，精选2/3 因此全灭
    # 空组、精选4 云端存活河南转圈。新版：多源全量候选（iptv-org
    # 国家+语言全量、iptv-org 仓库 streams 原始流、Free-TV 国家
    # 清单），与主清单允许重叠（优先能播，重叠线正是已验证能播
    # 的线），组内按 URL 去重；分段测活后取每组前 60 低并发(8)
    # 复测速度，按复测速度排序并设速度门槛（电影>=120KB/s、
    # 日韩>=80KB/s，达标不足 8 条时按速度补足 8 条），同名最多
    # 2 条，每组上限 40。无存活的组不入清单，不凑数；全灭不上传
    # 保留 KV 旧清单。
    try:
        _extra_sources = [
            ("国外-精选2", [
                "https://iptv-org.github.io/iptv/countries/jp.m3u",
                "https://iptv-org.github.io/iptv/languages/jpn.m3u",
                "https://raw.githubusercontent.com/iptv-org/iptv/master/streams/jp.m3u",
                "https://raw.githubusercontent.com/Free-TV/IPTV/master/playlists/playlist_japan.m3u8",
            ], 80),
            ("国外-精选3", [
                "https://iptv-org.github.io/iptv/countries/kr.m3u",
                "https://iptv-org.github.io/iptv/languages/kor.m3u",
                "https://raw.githubusercontent.com/iptv-org/iptv/master/streams/kr.m3u",
                "https://raw.githubusercontent.com/Free-TV/IPTV/master/playlists/playlist_korea.m3u8",
            ], 80),
            ("国外-精选4", [
                "https://iptv-org.github.io/iptv/categories/movies.m3u",
            ], 120),
        ]
        _extra = []
        for _g, _urls, _floor in _extra_sources:
            _seen_u = set()
            for _u in _urls:
                try:
                    _cands = _parse_m3u(fetch(_u, timeout=10), _g)
                except Exception as _ex:
                    print(f"[agg] {_g} 源拉取失败 {_u}: {_ex}")
                    continue
                _new = 0
                for _c in _cands:
                    if _c[2] not in _seen_u:
                        _seen_u.add(_c[2]); _extra.append(_c); _new += 1
                print(f"[agg] {_g} 源 {_u.rsplit('/', 1)[-1]} 候选 {_new} 条")
        if _extra:
            _eflags = _probe(_extra, "追加组测活")
            _ekept = []
            for _g, _urls, _floor in _extra_sources:
                _alive = sorted([(f, c) for c, f in zip(_extra, _eflags)
                                 if f and c[0] == _g], key=lambda x: -x[0])
                _cand_n = sum(1 for c in _extra if c[0] == _g)
                # 低并发复测前 60：并发 64 的速度被带宽争抢压低且
                # 不稳，复测速度才接近电视单播体感，治转圈选线
                _top = [c for _, c in _alive[:60]]
                _rpairs = []
                if _top:
                    _rflags = _probe(_top, f"{_g}复测", workers=8)
                    _rpairs = sorted([(f, c) for c, f in zip(_top, _rflags) if f],
                                     key=lambda x: -x[0])
                _good = [(f, c) for f, c in _rpairs if f >= _floor]
                _sel = _good if len(_good) >= 8 else _rpairs[:8]
                _gk, _name_cnt = [], {}
                for _f, _c in _sel:
                    if _name_cnt.get(_c[1], 0) >= 2:
                        continue
                    _name_cnt[_c[1]] = _name_cnt.get(_c[1], 0) + 1
                    _gk.append((_f, _c))
                    if len(_gk) >= 40:
                        break
                _gsp = [f for f, _ in _gk]
                print(f"[agg] {_g} 候选{_cand_n} 首测存活{len(_alive)} "
                      f"复测存活{len(_rpairs)} 达标(>={_floor}KB/s){len(_good)} "
                      f"入组{len(_gk)}"
                      + (f"，复测速度KB/s 最慢{min(_gsp):.0f}/中位{sorted(_gsp)[len(_gsp)//2]:.0f}/最快{max(_gsp):.0f}"
                         if _gsp else ""))
                _ekept.extend(c for _, c in _gk)
            if _ekept:
                _m3u = "#EXTM3U\n" + "".join(
                    f'#EXTINF:-1 group-title="{g}",{n}\n{u}\n' for g, n, u in _ekept)
                print(f"[agg] 追加组已上传面板 KV: {_panel_upload('/extra-upload', _m3u)}")
            else:
                print("[agg] 追加组全灭，不上传，保留 KV 旧清单")
    except Exception as _ex:
        print(f"[agg] 追加组跳过（保留 KV 旧清单）: {_ex}")

    # 国内规范分组：按频道名归入央视/卫视/港澳台/河南本地/地方/影视等
    # 标准分组（参考 vbskycn/iptv 分类），音乐合集/斗鱼等非电视组剔除，
    # 国外组保持不变；分组顺序固定，央视按台号、卫视按省份排序
    import collections
    GROUP_ORDER=["央视","卫视","港澳台","河南本地","股市财经","地方频道","新闻财经","影视剧场","综艺娱乐","体育","少儿动画","纪录科教","音乐","数字频道","其他国内"]
    CAPS={"地方频道":220,"影视剧场":160,"综艺娱乐":80,"新闻财经":80,"纪录科教":80,"少儿动画":60,"港澳台":60,"音乐":30,"数字频道":60,"其他国内":80}
    DROP_GROUP=("小马音乐","DJ音乐","歌星金曲","斗鱼","虎牙","一起看","看直播说明","手工绘画")
    PROVINCES=["北京","天津","河北","山西","内蒙古","辽宁","吉林","黑龙江","上海","江苏","浙江","安徽","福建","江西","山东","河南","湖北","湖南","广东","广西","海南","重庆","四川","贵州","云南","西藏","陕西","甘肃","青海","宁夏","新疆","深圳","厦门","大湾区","东南","海峡","三沙","兵团","康巴","安多","农林","旅游","星空","东方"]
    CCTV_DIGITAL=("风云","怀旧剧场","第一剧场","电视指南","文化精品","世界地理","兵器科技","女性时尚","央视台球","高尔夫","梨园","老故事","发现之旅","卫生健康","中国天气","放映室")
    def classify(group,name):
        if group.startswith("国外-"): return group
        if any(k in group for k in DROP_GROUP): return None
        if "8K" in name: return None
        if name.startswith("CCTV") or name.startswith("CGTN") or "央视" in name:
            return "数字频道" if any(k in name for k in CCTV_DIGITAL) else "央视"
        if any(k in name for k in ("第一财经","东方财经","证券资讯","财富天下","深圳财经生活","广东经济科教","湖北经视")): return "股市财经"
        if name.startswith("凤凰"): return "港澳台"
        if "卫视" in name: return "卫视"
        if name.startswith(("河南","郑州")): return "河南本地"
        if any(k in name for k in ("少儿","动画","卡通","儿童","哈哈")): return "少儿动画"
        if any(k in name for k in ("体育","足球","篮球","赛车","搏击","台球","高尔夫","网球","羽毛球","乒乓")): return "体育"
        if any(k in name for k in ("纪录","科教","科学","探索","地理","历史","军事","国防","农业","农科","教育")): return "纪录科教"
        if any(k in name for k in ("新闻","财经","经济","资讯","政法","法治")): return "新闻财经"
        if any(k in name for k in ("电影","影院","剧场","电视剧","影视","怀旧","经典")): return "影视剧场"
        if any(k in name for k in ("综艺","娱乐","生活","都市","时尚","美食","旅游","文旅","戏曲","曲艺")): return "综艺娱乐"
        if any(k in name for k in ("音乐","金曲","DJ")): return "音乐"
        if any(name.startswith(p) for p in PROVINCES): return "地方频道"
        if any(k in group for k in ("地方","综合","IPTV","IPV4","河南")): return "地方频道"
        if "纪录" in group: return "纪录科教"
        if "少儿" in group: return "少儿动画"
        if "电影" in group or "影视" in group or "剧场" in group: return "影视剧场"
        return "其他国内"
    def sort_key(ch):
        g,n,u=ch
        gi=GROUP_ORDER.index(g) if g in GROUP_ORDER else 100
        m=re.match(r'CCTV(\d+)',n)
        if g=="央视": return (gi, int(m.group(1)) if m else 99, n)
        if g=="卫视":
            pi=next((i for i,p in enumerate(PROVINCES) if n.startswith(p)),99)
            return (gi,pi,n)
        return (gi,0,n)
    def regroup(channels):
        # 同名台按 测活速度×来源权重 降序，电视默认播第一条；
        # 运营商/官方源小幅加权，防快但来路杂的线压过真线路；
        # 同源(/24或同主机)只取一条保多样性；转播域名兜底再滤一次
        channels=[c for c in channels if not is_relay_url(c[2])]
        channels=sorted(channels,
                        key=lambda c:-speed.get((c[1],c[2]),0)*host_weight(c[2]))
        out=[]; counts=collections.Counter()
        canon={}; canon_hosts={}
        for g,n,u in channels:
            if "河南" in g and not n.startswith(("河南","郑州")) and not g.startswith("国外-"):
                n="河南"+n
            ng=classify(g,n)
            key=re.sub(r'(4K超高清|超高清|高清|HD)$','',n)
            if canon.get(key,0)>=3: continue
            from urllib.parse import urlsplit as _us
            _h=_us(u).hostname or ""
            _hk=".".join(_h.split(".")[:3]) if re.match(r'^\d+\.\d+\.\d+\.\d+$',_h) else _h
            if _hk in canon_hosts.setdefault(key,set()): continue
            canon_hosts[key].add(_hk)
            canon[key]=canon.get(key,0)+1
            if ng is None: continue
            if counts[ng]>=CAPS.get(ng,10000): continue
            counts[ng]+=1; out.append((ng,n,u))
        domestic=[c for c in out if not c[0].startswith("国外-")]
        foreign=[c for c in out if c[0].startswith("国外-")]
        domestic.sort(key=sort_key)
        return domestic+foreign
    _stage("阶段4/4 规范分组排序并写出清单")
    _before=len(channels)
    channels=regroup(channels)
    # CCTV2 复制一份进股市财经专组（央视组原样保留）
    _cctv2=[c for c in channels if c[0]=="央视" and c[1]=="CCTV2"]
    if _cctv2:
        _idx=max((i for i,c in enumerate(channels) if c[0]=="股市财经"),default=-1)
        for c in _cctv2:
            _idx+=1; channels.insert(_idx,("股市财经","CCTV2财经",c[2]))
    print(f"[agg] 规范分组 {_before} -> {len(channels)} 条")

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
                          "url": "https://tvbox-api-backup-3gj.pages.dev/live_agg.m3u"}]})
    # 记录本轮清单来源与时间：本地版靠它获得云端保护期
    save_json(os.path.join(REPO, "agg_meta.json"),
              {"origin": agg_origin(), "generated_at_ts": int(time.time()),
               "lines": len(channels)})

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
    print(f"[agg] 直播聚合完成：{ok_lists} 份清单 -> {len(channels)} 条频道线路，总耗时 {time.time()-_t_start:.0f}s", flush=True)


if __name__ == "__main__":
    main()
