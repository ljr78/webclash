#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
WebClash (webclash)
--------------------------------
- 支持多个机场订阅（Clash YAML / Base64 v2ray 链接 / 明文链接），合并生成 mihomo 节点
- 左侧导航式 Web 管理：首页 / 代理 / 订阅 / 连接 / 规则 / 日志 / 测试 / 设置
- 侧边栏实时显示上下行速率与内核内存占用
- 通过 mihomo 内核对外提供 HTTP/SOCKS 混合代理端口（默认 7890）

仅使用 Python 标准库，无第三方依赖。
"""

import base64
import hashlib
import json
import os
import re
import socket
import subprocess
import threading
import time
import urllib.error
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

APP_NAME = "WebClash"
APP_VERSION = "1.3.40"

# ---- 延迟加载的重型模块 -------------------------------------------------
# urllib.request 会连带 http.client / ssl / email，concurrent.futures 也不轻。
# 这些只在拉订阅、测速、更新内核时才用到，启动阶段不必导入，因此改成首次用时再导入：
# 冷启动少 15ms 左右，进程能更早开始监听端口。
_urllib_request = None


def _ureq():
    """按需导入 urllib.request（首次调用后缓存）"""
    global _urllib_request
    mod = _urllib_request
    if mod is None:
        import urllib.request as mod
        _urllib_request = mod
    return mod


def _pool(max_workers):
    """按需导入线程池"""
    from concurrent.futures import ThreadPoolExecutor
    return ThreadPoolExecutor(max_workers=max_workers)


def _token_hex(n):
    """按需导入 secrets 生成随机串"""
    import secrets
    return secrets.token_hex(n)
FAVICON_SVG = """<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64" viewBox="0 0 24 24"><defs><linearGradient id="t" x1="2" y1="1" x2="22" y2="23" gradientUnits="userSpaceOnUse"><stop offset="0" stop-color="#5b8cff"/><stop offset=".55" stop-color="#3b82f6"/><stop offset="1" stop-color="#0fb6d6"/></linearGradient></defs><rect width="24" height="24" rx="6.4" fill="url(#t)"/><path d="M19.4 13.2A8.7 8.7 0 0 1 11.2 20.4" fill="none" stroke="#fff" stroke-opacity=".34" stroke-width="1.2" stroke-linecap="round"/><path d="M13.6 2.9 5.2 13.2h5.1l-.9 8.1 8.6-11.2h-5.2z" fill="#fff"/></svg>"""


# 缺省管理员密码：888888（salt 固定，哈希预先算好，装完即可登录、登录后再改）
DEFAULT_PASS_SALT = "webclash"
DEFAULT_PASS_SHA = "2fcc991fce8a61dea724b591308859a978a091df0d116af048da07e5f89a027e"

CONF_DIR = "/etc/webclash"
CONF_PATH = os.path.join(CONF_DIR, "config.json")
STORE_DIR = os.path.join(CONF_DIR, "airports")
MIHOMO_DIR = "/etc/mihomo"
MIHOMO_CONFIG = os.path.join(MIHOMO_DIR, "config.yaml")
PROVIDER_DIR = os.path.join(MIHOMO_DIR, "providers")
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
MIHOMO_BIN = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bin", "mihomo")
TEST_URL = "http://www.gstatic.com/generate_204"

DEFAULT_CONF = {
    "airports": [],
    "proxy_port": 7890,
    "web_port": 36688,
    "api_port": 36680,
    "secret": "",
    "admin_user": "admin",
    "pass_salt": DEFAULT_PASS_SALT,
    "pass_sha256": DEFAULT_PASS_SHA,
    "mode": "rule",
    "rule_source": "builtin",
    "auto_update_hours": 6,
    "core_mirror": "auto",
    "sub_url": "",
    "sub_updated_at": 0,
    "sub_node_count": 0,
    "sub_error": "",
}

_locks = threading.Lock()
_sessions = {}            # sha256(token) -> 过期时间戳（存哈希，不落原始 token）
_login_fail = {}          # ip -> [失败次数, 最近失败时间]
SESSION_PATH = os.path.join(CONF_DIR, "sessions.json")
SESSION_TTL = 12 * 3600
# 配置文件读写共用一把可重入锁，避免并发请求互相覆盖（改密码被旧内容回写是历史 bug）
_conf_lock = threading.RLock()
# 配置缓存：按文件 mtime/size/inode 失效，避免每个请求反复读盘解析
_conf_cache = {"key": None, "conf": None}


# ---------------------------------------------------------------- config ----
def _conf_key():
    try:
        st = os.stat(CONF_PATH)
    except OSError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino)


def _read_conf_file(path):
    with open(path, "r", encoding="utf-8") as f:
        obj = json.load(f)
    if not isinstance(obj, dict):
        raise ValueError("配置不是对象")
    return obj


def load_conf():
    with _conf_lock:
        os.makedirs(CONF_DIR, exist_ok=True)
        key = _conf_key()
        if key is not None and _conf_cache["key"] == key and _conf_cache["conf"] is not None:
            return dict(_conf_cache["conf"])
        conf = dict(DEFAULT_CONF)
        dirty = False
        if key is not None:
            try:
                conf.update(_read_conf_file(CONF_PATH))
            except Exception:
                # 主配置损坏：退回备份，实在不行才用默认值（避免静默丢机场/密码）
                try:
                    conf.update(_read_conf_file(CONF_PATH + ".bak"))
                    dirty = True          # 从备份恢复后立刻把主文件写正
                except Exception:
                    pass
        if not conf.get("secret"):
            conf["secret"] = _token_hex(16)
            dirty = True
        if not conf.get("pass_salt"):
            conf["pass_salt"] = _token_hex(8)
            conf["pass_sha256"] = hash_pass("888888", conf["pass_salt"])
            dirty = True
        if conf.get("sub_url") and not conf.get("airports"):
            conf["airports"] = [{
                "id": 1, "name": conf.get("sub_name") or "默认机场",
                "url": conf["sub_url"], "enabled": True,
                "node_count": conf.get("sub_node_count", 0),
                "updated_at": conf.get("sub_updated_at", 0),
                "error": conf.get("sub_error", ""),
            }]
            dirty = True
        # 只有真的补齐/迁移过才落盘：以前每次读都写，会把别处刚改的密码覆盖掉
        if dirty:
            save_conf(conf)
        _conf_cache.update(key=_conf_key(), conf=dict(conf))
        return conf


def update_conf(fn):
    """在锁内完成“读-改-写”，用于密码等不能丢的字段"""
    with _conf_lock:
        conf = load_conf()
        out = fn(conf)
        save_conf(conf)
        return conf, out


def save_conf(conf):
    with _conf_lock:
        os.makedirs(CONF_DIR, exist_ok=True)
        tmp = CONF_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(conf, f, ensure_ascii=False, indent=2)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        os.chmod(tmp, 0o600)
        # 落盘前先留一份备份，主文件损坏时还能读回来
        if os.path.exists(CONF_PATH):
            try:
                import shutil
                shutil.copy2(CONF_PATH, CONF_PATH + ".bak")
            except OSError:
                pass
        os.replace(tmp, CONF_PATH)
        _conf_cache.update(key=_conf_key(), conf=dict(conf))


def hash_pass(password, salt):
    return hashlib.sha256((salt + str(password)).encode("utf-8")).hexdigest()


# ------------------------------------------------------------- sessions ----
def sess_key(token):
    return hashlib.sha256(("webclash-sess:" + str(token)).encode("utf-8")).hexdigest()


def load_sessions():
    """登录状态落盘：面板/服务器重启后浏览器不必重新输密码"""
    try:
        with open(SESSION_PATH, "r", encoding="utf-8") as f:
            obj = json.load(f)
        now = time.time()
        for k, v in (obj or {}).items():
            try:
                v = float(v)
            except (TypeError, ValueError):
                continue
            if v > now:
                _sessions[k] = v
    except Exception:
        pass


def save_sessions():
    try:
        os.makedirs(CONF_DIR, exist_ok=True)
        now = time.time()
        data = {}
        for k, v in list(_sessions.items()):
            if v > now:
                data[k] = v
            else:
                _sessions.pop(k, None)
        tmp = SESSION_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
        os.chmod(tmp, 0o600)
        os.replace(tmp, SESSION_PATH)
    except Exception:
        pass


def next_airport_id(conf):
    return max([int(a.get("id") or 0) for a in conf.get("airports", [])] or [0]) + 1


def find_airport(conf, aid):
    for a in conf.get("airports", []):
        if str(a.get("id")) == str(aid):
            return a
    return None


def provider_key(aid):
    return "ap%s" % aid


_local_opener = None
_opener_lock = threading.Lock()


def local_opener():
    """访问本机/内网时显式忽略系统代理环境变量（机器上设了 http_proxy 时否则会全部失败）"""
    global _local_opener
    with _opener_lock:
        if _local_opener is None:
            _local_opener = _ureq().build_opener(_ureq().ProxyHandler({}))
        return _local_opener


# ------------------------------------------------------------- mihomo api --
def api(method, path, body=None, timeout=8):
    conf = load_conf()
    url = "http://127.0.0.1:%d%s" % (int(conf["api_port"]), path)
    data = None
    headers = {"Authorization": "Bearer " + conf["secret"]}
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = _ureq().Request(url, data=data, headers=headers, method=method)
    with local_opener().open(req, timeout=timeout) as r:
        raw = r.read()
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except Exception:
        return {"raw": raw.decode("utf-8", "ignore")}


def systemctl(action, unit="mihomo"):
    try:
        p = subprocess.run(["systemctl", action, unit], capture_output=True, timeout=60)
        return p.returncode == 0, (p.stderr or p.stdout).decode("utf-8", "ignore").strip()
    except Exception as e:
        return False, str(e)


def unit_active(unit):
    try:
        p = subprocess.run(["systemctl", "is-active", unit], capture_output=True, timeout=10)
        return p.stdout.decode().strip() == "active"
    except Exception:
        return False


# --------------------------------------------------------- runtime stats ---
_pid_cache = {"pid": 0, "ts": 0.0}
_traffic_lock = threading.Lock()
_traffic_last = {"ts": 0.0, "up": 0, "down": 0}
_traffic_cache = {"ts": 0.0, "data": None}


def mihomo_pid():
    now = time.time()
    pid = _pid_cache.get("pid") or 0
    if pid and os.path.exists("/proc/%d" % pid):
        return pid
    pid = 0
    try:
        p = subprocess.run(["systemctl", "show", "-p", "MainPID", "--value", "mihomo"],
                           capture_output=True, timeout=5)
        pid = int((p.stdout or b"").decode().strip() or 0)
    except Exception:
        pid = 0
    if not pid:
        try:
            for d in os.listdir("/proc"):
                if not d.isdigit():
                    continue
                try:
                    with open("/proc/%s/comm" % d) as f:
                        if f.read().strip() == "mihomo":
                            pid = int(d)
                            break
                except Exception:
                    continue
        except Exception:
            pid = 0
    _pid_cache.update(pid=pid, ts=now)
    return pid


def proc_rss_kb(pid):
    if not pid:
        return 0
    try:
        with open("/proc/%d/status" % pid, encoding="utf-8", errors="ignore") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
    except Exception:
        pass
    return 0


def process_uptime(pid):
    if not pid:
        return 0
    try:
        with open("/proc/%d/stat" % pid) as f:
            parts = f.read().rsplit(") ", 1)[-1].split()
        start_ticks = float(parts[19])
        with open("/proc/uptime") as f:
            uptime = float(f.read().split()[0])
        return max(0, int(uptime - start_ticks / os.sysconf("SC_CLK_TCK")))
    except Exception:
        return 0


def traffic_sample():
    """实时速率：对 /connections 的累计字节做差分（服务端缓存上一次采样）

    多个浏览器标签同时轮询时共享同一次采样，避免互相把速率算成 0。
    """
    now = time.time()
    if _traffic_cache["data"] and now - _traffic_cache["ts"] < 1.2:
        return _traffic_cache["data"]
    up = down = 0
    conns_n = 0
    err = ""
    try:
        data = api("GET", "/connections", timeout=5)
        up = int(data.get("uploadTotal") or 0)
        down = int(data.get("downloadTotal") or 0)
        conns_n = len(data.get("connections") or [])
    except Exception as e:
        err = str(e)
    now = time.time()
    with _traffic_lock:
        prev = dict(_traffic_last)
        _traffic_last.update(ts=now, up=up, down=down)
    us = ds = 0.0
    dt = now - float(prev.get("ts") or 0)
    if not err and prev.get("ts") and dt > 0.2:
        us = max(0.0, (up - prev["up"]) / dt)
        ds = max(0.0, (down - prev["down"]) / dt)
    pid = mihomo_pid()
    out = {
        "ok": not err, "error": err, "ts": now,
        "upload_total": up, "download_total": down,
        "up_speed": round(us), "down_speed": round(ds),
        "connections": conns_n,
        "core_mem": proc_rss_kb(pid),
        "panel_mem": proc_rss_kb(os.getpid()),
        "core_uptime": process_uptime(pid),
        "core_pid": pid,
    }
    if not err:
        _traffic_cache.update(ts=now, data=out)
    return out


def exit_ip_test():
    """分别用「走代理」和「直连」请求出口 IP，便于确认代理是否真的生效"""
    conf = load_conf()
    proxy = "http://127.0.0.1:%d" % int(conf["proxy_port"])

    def one(key, handler):
        item = {"ip": "", "country": "", "error": ""}
        try:
            op = _ureq().build_opener(handler)
            r = op.open("http://ip-api.com/json/?fields=status,country,regionName,city,query&lang=zh-CN",
                        timeout=10)
            d = json.loads(r.read().decode("utf-8", "ignore"))
            item["ip"] = d.get("query") or ""
            item["country"] = " ".join([x for x in (d.get("country"), d.get("regionName"), d.get("city")) if x])
        except Exception as e:
            item["error"] = _site_err(str(e)) or str(e)
        return key, item

    # 两条链路并行探测：最坏情况从 24 秒缩到 10 秒左右
    out = {}
    jobs = [("proxy", _ureq().ProxyHandler({"http": proxy, "https": proxy})),
            ("direct", _ureq().ProxyHandler({}))]
    with _pool(2) as ex:
        for k, v in ex.map(lambda a: one(*a), jobs):
            out[k] = v
    return out


SITES = [
    {"key": "bili", "name": "哔哩哔哩大陆", "url": "https://www.bilibili.com/"},
    {"key": "bili_hk", "name": "哔哩哔哩港澳台", "url": "https://www.bilibili.com/bangumi/media/md28231846"},
    {"key": "bahamut", "name": "Bahamut Anime", "url": "https://ani.gamer.com.tw/"},
    {"key": "chatgpt", "name": "ChatGPT Web", "url": "https://chatgpt.com/"},
    {"key": "disney", "name": "Disney+", "url": "https://www.disneyplus.com/"},
    {"key": "gemini", "name": "Gemini", "url": "https://gemini.google.com/"},
    {"key": "muse", "name": "Muse AI", "url": "https://muse.ai/"},
    {"key": "netflix", "name": "Netflix", "url": "https://www.netflix.com/"},
    {"key": "prime", "name": "Prime Video", "url": "https://www.primevideo.com/"},
    {"key": "spotify", "name": "Spotify", "url": "https://open.spotify.com/"},
    {"key": "tiktok", "name": "TikTok", "url": "https://www.tiktok.com/"},
    {"key": "yt_premium", "name": "YouTube Premium", "url": "https://www.youtube.com/premium"},
]

SITE_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
           "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")


def _site_err(err):
    """把底层网络错误翻成人话，前端直接展示"""
    e = (err or "").lower()
    if "unreachable" in e:
        return "无法连接"
    if "timed out" in e or "timeout" in e:
        return "超时"
    if "reset" in e:
        return "连接被重置"
    if "handshake" in e or "certificate" in e or "ssl" in e:
        return "TLS 握手失败"
    if "refused" in e:
        return "连接被拒绝"
    if "name or service" in e or "nodename" in e or "getaddrinfo" in e:
        return "DNS 解析失败"
    return (err or "")[:60]


def site_servers():
    """把 SITES 和上次检测结果拼在一起返回给前端"""
    hist = load_conf().get("sitetest") or {}
    out = []
    for site in SITES:
        h = hist.get(site["key"]) or {}
        out.append({"key": site["key"], "name": site["name"], "url": site["url"],
                    "ok": h.get("ok"), "status": h.get("status", 0), "ms": h.get("ms", 0),
                    "error": h.get("error", ""), "at": h.get("at", 0)})
    return out


def site_probe(site):
    """经本机代理端口访问目标站点首页，返回状态码与往返耗时（连通性，不代表解锁）"""
    conf = load_conf()
    proxy = "http://127.0.0.1:%d" % int(conf["proxy_port"])
    r = {"key": site["key"], "name": site["name"], "ok": False, "status": 0,
         "ms": 0, "error": "", "at": int(time.time())}
    t0 = time.time()
    try:
        op = _ureq().build_opener(_ureq().ProxyHandler({"http": proxy, "https": proxy}))
        req = _ureq().Request(site["url"], method="GET",
                                     headers={"User-Agent": SITE_UA, "Accept": "*/*",
                                              "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
                                              "Range": "bytes=0-4095"})
        resp = op.open(req, timeout=10)
        r["status"] = int(getattr(resp, "status", 200) or 200)
        try:
            resp.read(4096)
        except Exception:
            pass
        r["ok"] = 200 <= r["status"] < 400
    except urllib.error.HTTPError as e:
        r["status"] = int(e.code)
        r["ok"] = 200 <= r["status"] < 400
        r["error"] = "" if r["ok"] else ("HTTP %d" % r["status"])
    except Exception as e:
        r["error"] = _site_err(str(e)) or e.__class__.__name__
    r["ms"] = int((time.time() - t0) * 1000)
    return r


def site_test(keys):
    picked = [s for s in SITES if (not keys or s["key"] in keys)]
    res = []
    with _pool(8) as ex:
        for one in ex.map(site_probe, picked):
            res.append(one)
    def upd(c):
        store = c.get("sitetest") or {}
        for one in res:
            store[one["key"]] = {"ok": one["ok"], "status": one["status"], "ms": one["ms"],
                                 "error": one["error"], "at": one["at"]}
        c["sitetest"] = store
    update_conf(upd)
    return res


# -------------------------------------------------------- yaml emit (mini) --
def _yaml_scalar(v):
    if v is True:
        return "true"
    if v is False:
        return "false"
    if v is None:
        return "null"
    if isinstance(v, (int, float)):
        return str(v)
    return json.dumps(str(v), ensure_ascii=False)


def _yaml_emit(obj, indent, out):
    pad = " " * indent
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, (dict, list)):
                out.append("%s%s:" % (pad, k))
                _yaml_emit(v, indent + 2, out)
            else:
                out.append("%s%s: %s" % (pad, k, _yaml_scalar(v)))
    elif isinstance(obj, list):
        for item in obj:
            if isinstance(item, dict):
                first = True
                for k, v in item.items():
                    if isinstance(v, (dict, list)):
                        out.append(("%s- %s:" % (pad, k)) if first else ("%s  %s:" % (pad, k)))
                        _yaml_emit(v, indent + 4, out)
                    else:
                        out.append((("%s- %s: " % (pad, k)) if first else ("%s  %s: " % (pad, k))) + _yaml_scalar(v))
                    first = False
            else:
                out.append("%s- %s" % (pad, _yaml_scalar(item)))


def proxies_to_yaml(proxies):
    lines = ["proxies:"]
    _yaml_emit(proxies, 2, lines)
    return "\n".join(lines) + "\n"


# --------------------------------------------------- subscription parsing --
def _b64try(s):
    s = s.strip().replace("\n", "").replace("\r", "")
    s = s.replace("-", "+").replace("_", "/")
    pad = (-len(s)) % 4
    try:
        return base64.b64decode(s + "=" * pad)
    except ValueError:            # binascii.Error 是 ValueError 的子类，一个分支够了
        return None


def _split_host_port(hp):
    if hp.startswith("["):
        end = hp.find("]")
        host = hp[1:end]
        rest = hp[end + 1:]
        return host, int(re.sub(r"\D", "", rest.split("/")[0]) or 0)
    if ":" in hp:
        host, port = hp.rsplit(":", 1)
        return host, int(re.sub(r"\D", "", port) or 0)
    return hp, 0


def _q(query):
    return {k: v[-1] for k, v in urllib.parse.parse_qs(query, keep_blank_values=True).items()}


def _parse_ss(url):
    body = url[len("ss://"):]
    name = ""
    if "#" in body:
        body, name = body.split("#", 1)
        name = urllib.parse.unquote(name)
    query = ""
    if "?" in body:
        body, query = body.split("?", 1)
    body = body.rstrip("/")
    if "@" in body:
        userinfo, hp = body.rsplit("@", 1)
        if ":" not in userinfo:
            dec = _b64try(userinfo)
            if dec:
                userinfo = dec.decode("utf-8", "ignore")
        method, _, password = userinfo.partition(":")
    else:
        dec = _b64try(body)
        if not dec:
            return None
        userinfo, _, hp = dec.decode("utf-8", "ignore").rpartition("@")
        method, _, password = userinfo.partition(":")
    host, port = _split_host_port(hp)
    if not host or not port:
        return None
    proxy = {"name": name or "%s:%d" % (host, port), "type": "ss",
             "server": host, "port": port, "cipher": method, "password": password, "udp": True}
    plugin = urllib.parse.unquote(_q(query).get("plugin", ""))
    if plugin.startswith("obfs"):
        proxy["plugin"] = "obfs"
        po = {"mode": "http"}
        for o in plugin.split(";")[1:]:
            if o.startswith("obfs="):
                po["mode"] = o.split("=", 1)[1]
            elif o.startswith("obfs-host="):
                po["host"] = o.split("=", 1)[1]
        proxy["plugin-opts"] = po
    return proxy


def _parse_ssr(url):
    dec = _b64try(url[len("ssr://"):])
    if not dec:
        return None
    txt = dec.decode("utf-8", "ignore")
    main, _, query = txt.partition("/?")
    parts = main.split(":")
    if len(parts) < 6:
        return None
    host, port = parts[0], int(parts[1] or 0)
    protocol, method, obfs = parts[2], parts[3], parts[4]
    password = (_b64try(parts[5]) or b"").decode("utf-8", "ignore")
    params = _q(query)
    name = (_b64try(params.get("remarks", "")) or b"").decode("utf-8", "ignore") or host
    proxy = {"name": name, "type": "ssr", "server": host, "port": port,
             "cipher": method, "password": password, "protocol": protocol, "obfs": obfs, "udp": True}
    if params.get("obfsparam"):
        proxy["obfs-param"] = (_b64try(params["obfsparam"]) or b"").decode("utf-8", "ignore")
    if params.get("protoparam"):
        proxy["protocol-param"] = (_b64try(params["protoparam"]) or b"").decode("utf-8", "ignore")
    return proxy


def _parse_vmess(url):
    dec = _b64try(url[len("vmess://"):])
    if not dec:
        return None
    try:
        j = json.loads(dec.decode("utf-8", "ignore"))
    except Exception:
        return None
    host = str(j.get("add", "")).strip()
    port = int(str(j.get("port", "0")) or 0)
    if not host or not port:
        return None
    proxy = {"name": j.get("ps") or "%s:%d" % (host, port), "type": "vmess", "server": host, "port": port,
             "uuid": str(j.get("id", "")), "alterId": int(str(j.get("aid", "0") or 0)),
             "cipher": j.get("scy") or "auto", "udp": True}
    net = (j.get("net") or "tcp").lower()
    if str(j.get("tls", "")).lower() in ("tls", "reality", "true", "1"):
        proxy["tls"] = True
        sni = j.get("sni") or j.get("host") or ""
        if sni:
            proxy["servername"] = sni
    if j.get("fp"):
        proxy["client-fingerprint"] = j["fp"]
    if j.get("alpn"):
        proxy["alpn"] = [a for a in str(j["alpn"]).split(",") if a]
    if net == "ws":
        opts = {"path": j.get("path") or "/"}
        if j.get("host"):
            opts["headers"] = {"Host": j["host"]}
        proxy["network"] = "ws"
        proxy["ws-opts"] = opts
    elif net == "grpc":
        proxy["network"] = "grpc"
        proxy["grpc-opts"] = {"grpc-service-name": j.get("path") or ""}
    elif net in ("h2", "http"):
        proxy["network"] = "h2"
        proxy["h2-opts"] = {"path": j.get("path") or "/",
                            "host": [h for h in str(j.get("host", "")).split(",") if h]}
    return proxy


def _parse_vless(url):
    u = urllib.parse.urlsplit(url)
    if not u.hostname:
        return None
    q = _q(u.query)
    proxy = {"name": urllib.parse.unquote(u.fragment) or "%s:%d" % (u.hostname, u.port or 443),
             "type": "vless", "server": u.hostname, "port": u.port or 443,
             "uuid": urllib.parse.unquote(u.username or ""), "udp": True}
    if q.get("flow"):
        proxy["flow"] = q["flow"]
    sec = (q.get("security") or "").lower()
    if sec in ("tls", "reality", "xtls"):
        proxy["tls"] = True
        sni = q.get("sni") or q.get("host") or ""
        if sni:
            proxy["servername"] = sni
        if q.get("fp"):
            proxy["client-fingerprint"] = q["fp"]
        if q.get("alpn"):
            proxy["alpn"] = [a for a in urllib.parse.unquote(q["alpn"]).split(",") if a]
    if sec == "reality":
        ro = {}
        pk = q.get("pbk") or q.get("public-key")
        if pk:
            ro["public-key"] = pk
        if q.get("sid"):
            ro["short-id"] = q["sid"]
        if ro:
            proxy["reality-opts"] = ro
    net = (q.get("type") or "tcp").lower()
    if net == "ws":
        opts = {"path": urllib.parse.unquote(q.get("path") or "/")}
        if q.get("host"):
            opts["headers"] = {"Host": q["host"]}
        proxy["network"] = "ws"
        proxy["ws-opts"] = opts
    elif net == "grpc":
        proxy["network"] = "grpc"
        proxy["grpc-opts"] = {"grpc-service-name": urllib.parse.unquote(q.get("serviceName") or "")}
    elif net in ("h2", "http"):
        proxy["network"] = "h2"
        proxy["h2-opts"] = {"path": urllib.parse.unquote(q.get("path") or "/"),
                            "host": [h for h in str(q.get("host", "")).split(",") if h]}
    return proxy


def _parse_trojan(url):
    u = urllib.parse.urlsplit(url)
    if not u.hostname:
        return None
    q = _q(u.query)
    proxy = {"name": urllib.parse.unquote(u.fragment) or "%s:%d" % (u.hostname, u.port or 443),
             "type": "trojan", "server": u.hostname, "port": u.port or 443,
             "password": urllib.parse.unquote(u.username or ""), "udp": True}
    if q.get("sni") or q.get("peer"):
        proxy["sni"] = q.get("sni") or q.get("peer")
    if str(q.get("allowInsecure", q.get("insecure", ""))).lower() in ("1", "true"):
        proxy["skip-cert-verify"] = True
    net = (q.get("type") or "tcp").lower()
    if net == "ws":
        opts = {"path": urllib.parse.unquote(q.get("path") or "/")}
        if q.get("host"):
            opts["headers"] = {"Host": q["host"]}
        proxy["network"] = "ws"
        proxy["ws-opts"] = opts
    elif net == "grpc":
        proxy["network"] = "grpc"
        proxy["grpc-opts"] = {"grpc-service-name": urllib.parse.unquote(q.get("serviceName") or "")}
    return proxy


def _parse_hy2(url):
    u = urllib.parse.urlsplit(url)
    if not u.hostname:
        return None
    q = _q(u.query)
    proxy = {"name": urllib.parse.unquote(u.fragment) or "%s:%d" % (u.hostname, u.port or 443),
             "type": "hysteria2", "server": u.hostname, "port": u.port or 443,
             "password": urllib.parse.unquote(u.username or "") + (
                 (":" + urllib.parse.unquote(u.password)) if u.password else ""), "udp": True}
    if q.get("sni"):
        proxy["sni"] = q["sni"]
    if str(q.get("insecure", "")).lower() in ("1", "true"):
        proxy["skip-cert-verify"] = True
    if q.get("obfs"):
        proxy["obfs"] = q["obfs"]
        if q.get("obfs-password"):
            proxy["obfs-password"] = q["obfs-password"]
    return proxy


def _parse_tuic(url):
    u = urllib.parse.urlsplit(url)
    if not u.hostname:
        return None
    q = _q(u.query)
    proxy = {"name": urllib.parse.unquote(u.fragment) or "%s:%d" % (u.hostname, u.port or 443),
             "type": "tuic", "server": u.hostname, "port": u.port or 443,
             "uuid": urllib.parse.unquote(u.username or ""),
             "password": urllib.parse.unquote(u.password or ""), "udp": True}
    if q.get("sni"):
        proxy["sni"] = q["sni"]
    if q.get("alpn"):
        proxy["alpn"] = [a for a in urllib.parse.unquote(q["alpn"]).split(",") if a]
    if str(q.get("allow_insecure", q.get("insecure", ""))).lower() in ("1", "true"):
        proxy["skip-cert-verify"] = True
    if q.get("congestion_control"):
        proxy["congestion-controller"] = q["congestion_control"]
    if q.get("udp_relay_mode"):
        proxy["udp-relay-mode"] = q["udp_relay_mode"]
    return proxy


_PARSERS = [
    ("ss://", _parse_ss), ("ssr://", _parse_ssr), ("vmess://", _parse_vmess),
    ("vless://", _parse_vless), ("trojan://", _parse_trojan),
    ("hysteria2://", _parse_hy2), ("hy2://", _parse_hy2), ("tuic://", _parse_tuic),
]


def _valid_proxy(p):
    if not p.get("server") or not p.get("port"):
        return False
    pk = (p.get("reality-opts") or {}).get("public-key")
    if pk:
        try:
            if len(base64.urlsafe_b64decode(pk + "=" * ((-len(pk)) % 4))) != 32:
                return False
        except Exception:
            return False
    return True


def parse_links(text):
    proxies, seen = [], set()
    for line in text.splitlines():
        line = line.strip()
        if not line or "://" not in line:
            continue
        for prefix, fn in _PARSERS:
            if line.startswith(prefix):
                try:
                    p = fn(line)
                except Exception:
                    p = None
                if p and _valid_proxy(p):
                    base = str(p["name"])
                    name, i = base, 2
                    while name in seen:
                        name = "%s #%d" % (base, i)
                        i += 1
                    p["name"] = name
                    seen.add(name)
                    proxies.append(p)
                break
    return proxies


def extract_clash_block(text, key="proxies"):
    lines = text.splitlines()
    start = None
    for i, l in enumerate(lines):
        if re.match(r"^%s\s*:\s*$" % key, l):
            start = i
            break
    if start is None:
        return None
    block = [lines[start]]
    for l in lines[start + 1:]:
        if l.strip() == "" or l.startswith((" ", "\t")) or l.lstrip().startswith("#"):
            block.append(l)
            continue
        break
    return "\n".join(block).rstrip() + "\n"


RULE_SKIP_TYPES = ("RULE-SET", "SUB-RULE", "GEOIP-CODE", "IP-ASN-EXT")
PASS_TARGETS = ("DIRECT", "REJECT", "REJECT-DROP", "PASS", "COMPATIBLE", "PROXY")


def extract_clash_rules(text):
    """从 Clash 订阅里取出顶层 rules，返回 ['DOMAIN,xg.com,PROXY', ...] 这样的扁平列表"""
    block = extract_clash_block(text, "rules")
    if not block:
        return []
    rules = []
    for line in block.splitlines()[1:]:
        s = line.strip()
        if not s.startswith("- "):
            continue
        v = s[2:].strip()
        if v[:1] in ("'", '"') and v[-1:] == v[:1]:
            v = v[1:-1]
        v = v.strip()
        if v:
            rules.append(v)
    return rules


def clash_group_names(text):
    block = extract_clash_block(text, "proxy-groups")
    if not block:
        return []
    names = []
    for m in re.finditer(r"(?m)^\s*-\s*\{?\s*name\s*:\s*(.+?)\s*[,}]", block):
        raw = m.group(1).strip()
        if raw[:1] in ("'", '"') and raw[-1:] == raw[:1]:
            raw = raw[1:-1]
        names.append(raw)
    return names


def rewrite_rule(rule, group_map=None):
    """把规则里的出口统一改写为 PROXY（DIRECT/REJECT 等保留）；不可支持的规则返回 None"""
    parts = [p.strip() for p in rule.split(",")]
    if len(parts) < 2:
        return None
    rtype = parts[0].upper()
    if rtype in RULE_SKIP_TYPES:
        return None
    if rtype == "MATCH":
        return None  # 统一由我们自己的兜底 MATCH 处理
    if rtype in ("AND", "OR", "NOT"):
        return None
    if len(parts) == 2:
        # 形如 MATCH,PROXY 已被过滤，其余两段式规则不合法
        return None
    target = parts[2]
    if target.upper() not in PASS_TARGETS:
        parts[2] = "PROXY"
    return ",".join(parts)


# 订阅里常见的“假节点”（流量、到期提示），不能当真正节点用
INFO_NODE_KEYS = ("剩余流量", "距离下次重置", "套餐到期", "到期时间", "过期时间", "官网", "重置剩余", "流量重置",
                   "节点协议已升级", "如您只有以下节点", "说明旧客户端", "请升级客户端", "客服")


def split_node_entries(block):
    """把 proxies 段拆成 (表头行, [每个节点的行组])，同时兼容块式与流式写法（- { name: xxx, ... }）"""
    header, entries = None, []
    for ln in (block or "").splitlines():
        if re.match(r"^\s*-(?:\s|$)", ln) and ln.strip() != "-":
            entries.append([ln])
        elif entries:
            entries[-1].append(ln)
        elif header is None:
            header = ln
    return header, entries


def entry_name(entry):
    if not entry:
        return None
    m = re.match(r"^\s*-\s*(?:\{\s*)?name\s*:\s*(.*)$", entry[0])
    if not m:
        return None
    raw = m.group(1).strip()
    if raw[:1] in ("'", '"'):
        q = raw[0]
        end = raw.find(q, 1)
        return raw[1:end] if end > 0 else raw.strip(q)
    return re.split(r"\s*[,}]\s*", raw, maxsplit=1)[0].strip()


def set_entry_name(entry, name):
    m = re.match(r"^(\s*-\s*(?:\{\s*)?name\s*:\s*)(.*)$", entry[0])
    if not m:
        return entry
    rest = m.group(2)
    if rest[:1] in ("'", '"'):
        q = rest[0]
        end = rest.find(q, 1)
        tail = rest[end + 1:] if end > 0 else ""
    else:
        tail = re.match(r"[^,}]*(.*)$", rest).group(1)
    entry[0] = m.group(1) + json.dumps(name, ensure_ascii=False) + tail
    return entry


def is_info_node(name):
    return any(k in (name or "") for k in INFO_NODE_KEYS)


def prepare_proxies(block, prefix=""):
    """过滤假节点、可选加机场前缀，返回 (新的 proxies 段文本, 节点数)"""
    header, entries = split_node_entries(block)
    out = []
    for e in entries:
        nm = entry_name(e)
        if nm is None or is_info_node(nm):
            continue
        body = "\n".join(e)
        if "server:" not in body or "port:" not in body:
            continue
        if prefix:
            set_entry_name(e, prefix + nm)
        out.append(e)
    if header is None:
        header = "proxies:"
    text = header + "\n" + "\n".join("\n".join(x) for x in out)
    return text.rstrip() + "\n", len(out)


def count_block_nodes(block):
    header, entries = split_node_entries(block)
    return sum(1 for e in entries if entry_name(e) is not None)


def prefix_block_names(block, prefix):
    if not prefix:
        return block
    return prepare_proxies(block, prefix)[0]


def convert_subscription(raw):
    text = raw.decode("utf-8", "ignore").strip()
    if not text:
        raise ValueError("订阅内容为空")
    if re.search(r"(?m)^\s*proxies\s*:", text):
        block = extract_clash_block(text)
        if not block:
            raise ValueError("Clash 配置里没找到 proxies 段")
        block, n = prepare_proxies(block, "")
        if n == 0:
            raise ValueError("订阅里没有节点")
        rules = extract_clash_rules(text)
        groups = clash_group_names(text)
        return {"kind": "clash", "data": block, "count": n,
                "rules": rules, "rule_count": len(rules), "groups": groups}
    body = text
    if "://" not in text:
        d = _b64try(text)
        if d:
            body = d.decode("utf-8", "ignore")
    proxies = parse_links(body)
    if not proxies:
        raise ValueError("无法识别的订阅格式（既不是 Clash 配置，也没解析到节点链接）")
    return {"kind": "links", "data": proxies, "count": len(proxies)}


def _parse_userinfo(headers):
    """机场订阅常带 subscription-userinfo / profile-title 头，解析用量与到期"""
    info = {}
    raw = (headers.get("subscription-userinfo") or "").strip()
    for k, v in re.findall(r"([A-Za-z_]+)\s*=\s*([^;]+)", raw):
        k = k.lower()
        v = v.strip()
        try:
            info[k] = int(float(v))
        except Exception:
            pass
    title = (headers.get("profile-title") or "").strip()
    if title:
        if title.lower().startswith("base64:"):
            try:
                title = base64.b64decode(title[7:] + "===").decode("utf-8", "ignore")
            except Exception:
                title = title[7:]
        info["title"] = title.strip()
    return info


def fetch_subscription(url, timeout=40):
    """拉订阅：显式忽略系统代理环境变量，并带上机场认的 UA（默认 python-urllib 常被 403）"""
    req = _ureq().Request(url, headers={"User-Agent": "clash-verge/v1.5.11", "Accept": "*/*"})
    with local_opener().open(req, timeout=timeout) as r:
        body = r.read()
        hdrs = {k.lower(): v for k, v in r.headers.items()}
    return body, hdrs


# ------------------------------------------------- 来源主机反查（连接页）---
_rdns_cache = {}          # ip -> (ts, hostname)
_RDNS_TTL = 600


def _rdns_one(ip):
    now = time.time()
    hit = _rdns_cache.get(ip)
    if hit and now - hit[0] < _RDNS_TTL:
        return hit[1]
    return None


def resolve_hosts(ips):
    """把一批内网/本机来源 IP 反查为主机名；带缓存，超时 0.6s，失败返回空串"""
    out = {}
    todo = []
    for ip in set(ips):
        if not ip:
            continue
        hit = _rdns_one(ip)
        if hit is not None:
            out[ip] = hit
        else:
            todo.append(ip)
    if todo:
        def _one(ip):
            try:
                return ip, socket.gethostbyaddr(ip)[0]
            except Exception:
                return ip, ""
        try:
            import concurrent.futures as _cf
            with _cf.ThreadPoolExecutor(max_workers=min(8, len(todo))) as ex:
                futs = [ex.submit(_one, ip) for ip in todo]
                for f in _cf.as_completed(futs, timeout=0.8):
                    try:
                        ip, name = f.result(timeout=0.2)
                    except Exception:
                        continue
                    name = (name or "").split(".")[0]
                    out[ip] = name
                    _rdns_cache[ip] = (time.time(), name)
        except Exception:
            pass
        for ip in todo:
            out.setdefault(ip, "")
            if ip not in _rdns_cache:
                _rdns_cache[ip] = (time.time(), "")
    return out


# ------------------------------------------------------- 内核版本管理 ---
GH_API = "https://api.github.com/repos/MetaCubeX/mihomo/releases/latest"
GH_DL = "https://github.com/MetaCubeX/mihomo/releases/download"

# 国内常用的 GitHub 加速站（前缀式：<镜像><原始 GitHub 地址>）
# 这些站时好时坏，所以一律运行期实测，不写死在代码里的"可用"判断
GH_MIRRORS = [
    ("none",      "不使用加速（直连 GitHub）", ""),
    ("ghproxy",   "gh-proxy.com",            "https://gh-proxy.com/"),
    ("ghproxyorg","gh-proxy.org",            "https://gh-proxy.org/"),
    ("catmak",    "gh.catmak.name",          "https://gh.catmak.name/"),
    ("ghproxynet","ghproxy.net",             "https://ghproxy.net/"),
    ("moeyy",     "github.moeyy.xyz",        "https://github.moeyy.xyz/"),
    ("llkk",      "gh.llkk.cc",              "https://gh.llkk.cc/"),
]


def mirror_list():
    return [{"id": i, "name": n, "prefix": p} for i, n, p in GH_MIRRORS]


def mirror_name(mid):
    for i, n, _p in GH_MIRRORS:
        if i == mid:
            return n
    return mid


def mirror_url(url, mid):
    for i, _n, p in GH_MIRRORS:
        if i == mid and p:
            return p + url
    return url


def probe_mirror(url, timeout=9):
    """取该地址前 2KB，校验是不是 gzip 开头（内核包是 .gz）"""
    t = time.time()
    try:
        req = _ureq().Request(url, headers={
            "Range": "bytes=0-2047", "User-Agent": "webclash/%s" % APP_VERSION})
        r = local_opener().open(req, timeout=timeout)
        b = r.read(2048)
        ms = int((time.time() - t) * 1000)
        if r.status in (200, 206) and len(b) > 512 and b[:2] == b"\x1f\x8b":
            return {"ok": True, "ms": ms, "error": ""}
        return {"ok": False, "ms": ms, "error": "返回内容不是内核包（%d 字节）" % len(b)}
    except urllib.error.HTTPError as e:
        return {"ok": False, "ms": int((time.time() - t) * 1000), "error": "HTTP %s" % e.code}
    except Exception as e:
        return {"ok": False, "ms": int((time.time() - t) * 1000), "error": str(e)[:90]}


def probe_mirrors(asset_url, ids=None):
    """并发探测各加速站对一个真实内核包地址的可用性与延迟"""
    targets = [m for m in GH_MIRRORS if (not ids or m[0] in ids)]

    def job(m):
        r = probe_mirror(mirror_url(asset_url, m[0]))
        r.update(id=m[0], name=m[1])
        return r

    with _pool(6) as ex:
        return list(ex.map(job, targets))


def parse_ver(txt):
    m = re.search(r"v?(\d+)\.(\d+)\.(\d+)", txt or "")
    return (int(m.group(1)), int(m.group(2)), int(m.group(3))) if m else (0, 0, 0)


_CORE_API_CACHE = {"ts": 0.0, "ver": ""}


def _core_api_version():
    """内核版本（走 REST，缓存 5 秒）；失败时抛异常，让调用方知道内核没在跑"""
    now = time.time()
    if now - _CORE_API_CACHE["ts"] < 5:
        return _CORE_API_CACHE["ver"]
    ver = api("GET", "/version", timeout=2).get("version", "")
    _CORE_API_CACHE.update(ts=now, ver=ver)
    return ver


_CORE_BIN_CACHE = {"ts": 0, "ver": ""}


_CORE_LATEST_CACHE = {"ts": 0.0, "data": None}


def core_bin_version():
    """本地内核二进制版本（缓存 300 秒，避免频繁起子进程）"""
    now = time.time()
    if now - _CORE_BIN_CACHE["ts"] < 300 and _CORE_BIN_CACHE["ver"]:
        return _CORE_BIN_CACHE["ver"]
    v, _ = core_local_version()
    _CORE_BIN_CACHE.update(ts=now, ver=v)
    return v


def core_local_version():
    if not os.path.exists(MIHOMO_BIN):
        return "", (0, 0, 0)
    try:
        p = subprocess.run([MIHOMO_BIN, "-v"], capture_output=True, timeout=20)
        out = (p.stdout + p.stderr).decode("utf-8", "ignore").strip()
        m = re.search(r"v?(\d+\.\d+\.\d+)", out)
        v = m.group(1) if m else ""
        return v, parse_ver(v)
    except Exception:
        return "", (0, 0, 0)


def _http_get(url, timeout=25, conf=None):
    """先直连，失败再走本机代理（国内直连 GitHub 常被重置）"""
    hdrs = {"User-Agent": "webclash/%s" % APP_VERSION, "Accept": "application/vnd.github+json"}
    last = None
    handlers = [_ureq().ProxyHandler({})]
    if conf:
        pr = "http://127.0.0.1:%d" % int(conf["proxy_port"])
        handlers.append(_ureq().ProxyHandler({"http": pr, "https": pr}))
    for h in handlers:
        try:
            op = _ureq().build_opener(h)
            req = _ureq().Request(url, headers=hdrs)
            return op.open(req, timeout=timeout)
        except Exception as e:
            last = e
    raise last


# CPU 架构 → mihomo 发布包后缀（按优先级排列，取第一个命中的）
_ARCH_CANDIDATES = {
    "x86_64": ("amd64", ("amd64-compatible", "amd64")),
    "amd64": ("amd64", ("amd64-compatible", "amd64")),
    "aarch64": ("arm64", ("arm64", "arm64-compatible")),
    "arm64": ("arm64", ("arm64", "arm64-compatible")),
    "armv8l": ("arm64", ("arm64",)),
    "armv7l": ("armv7", ("armv7",)),
    "armv7": ("armv7", ("armv7",)),
    "armv6l": ("armv6", ("armv6",)),
    "armv6": ("armv6", ("armv6",)),
    "i386": ("386", ("386",)),
    "i486": ("386", ("386",)),
    "i586": ("386", ("386",)),
    "i686": ("386", ("386",)),
    "riscv64": ("riscv64", ("riscv64",)),
    "loongarch64": ("loong64", ("loong64", "loongarch64")),
    "mips64": ("mips64", ("mips64",)),
    "mips64el": ("mips64le", ("mips64le",)),
    "mips64le": ("mips64le", ("mips64le",)),
    "s390x": ("s390x", ("s390x",)),
    "ppc64le": ("ppc64le", ("ppc64le",)),
}


def core_platform():
    """返回 (架构标签, 候选包后缀列表)，用于挑选适配当前 CPU 的内核"""
    m = ""
    try:
        m = os.uname().machine or ""
    except Exception:
        m = ""
    key = m.lower()
    label, cands = _ARCH_CANDIDATES.get(key, (key or "unknown", (key,) if key else ()))
    return label, cands


def _pick_asset(assets, cands):
    """在发布资源里按候选后缀挑 .gz 包，要求形如 mihomo-linux-<cand>-v1.2.3.gz"""
    names = [a.get("name") or "" for a in (assets or [])]
    for cand in cands:
        rx = re.compile(r"^mihomo-linux-%s-v\d.*\.gz$" % re.escape(cand))
        for n in names:
            if rx.match(n):
                return n
    return ""


def _latest_tag_by_redirect():
    """GitHub API 被限流（403）时的备用取版本号办法：看 releases/latest 的重定向地址"""
    conf = load_conf()
    pr = "http://127.0.0.1:%d" % int(conf["proxy_port"])
    for h in (_ureq().ProxyHandler({}), _ureq().ProxyHandler({"http": pr, "https": pr})):
        try:
            op = _ureq().build_opener(h)
            req = _ureq().Request("https://github.com/MetaCubeX/mihomo/releases/latest",
                                         method="HEAD", headers={"User-Agent": "webclash/%s" % APP_VERSION})
            r = op.open(req, timeout=20)
            final = r.geturl() or ""
            m = re.search(r"/tag/(v?[0-9][\w.\-]*)", final)
            if m:
                tag = m.group(1)
                return tag if tag.startswith("v") else "v" + tag
            m = re.search(r"/tag/(v?[0-9][\w.\-]*)", r.headers.get("Location") or "")
            if m:
                return m.group(1)
        except Exception:
            continue
    return ""


def core_latest():
    conf = load_conf()
    tag = ""
    assets = []
    published = ""
    try:
        with _http_get(GH_API, timeout=25, conf=conf) as r:
            data = json.loads(r.read().decode("utf-8", "ignore"))
        tag = data.get("tag_name") or ""
        assets = data.get("assets") or []
        published = data.get("published_at") or ""
    except Exception as e:
        # API 限流/被墙：退回重定向取版本号，再按命名规则拼包名
        tag = _latest_tag_by_redirect()
        if not tag:
            raise e
    ver = tag.lstrip("v")
    arch, cands = core_platform()
    asset = _pick_asset(assets, cands)
    if not asset and tag:
        asset = "mihomo-linux-%s-%s.gz" % (cands[0] if cands else arch, tag)
    return {"version": ver, "tag": tag, "asset": asset, "arch": arch,
            "platform": "linux/" + arch,
            "url": ("%s/%s/%s" % (GH_DL, tag, asset)) if asset else "",
            "published": published}


def core_install(url, want_version=""):
    """下载 → 校验 → 备份旧内核 → 替换 → 重启，失败自动回滚"""
    conf = load_conf()
    tmp_gz = "/tmp/webclash_core.gz"
    tmp_bin = MIHOMO_BIN + ".new"
    import gzip
    import shutil
    with _http_get(url, timeout=180, conf=conf) as r, open(tmp_gz, "wb") as f:
        shutil.copyfileobj(r, f)
    if os.path.getsize(tmp_gz) < 1000000:
        raise ValueError("下载文件异常（体积过小）")
    with gzip.open(tmp_gz, "rb") as gz, open(tmp_bin, "wb") as out:
        shutil.copyfileobj(gz, out)
    os.chmod(tmp_bin, 0o755)
    p = subprocess.run([tmp_bin, "-v"], capture_output=True, timeout=20)
    out = (p.stdout + p.stderr).decode("utf-8", "ignore")
    if "mihomo" not in out.lower():
        raise ValueError("新内核无法运行：" + out.strip()[:200])
    if want_version and parse_ver(out) != parse_ver(want_version):
        raise ValueError("新内核版本不符：%s" % out.strip()[:80])
    try:
        t = subprocess.run([tmp_bin, "-t", "-d", MIHOMO_DIR], capture_output=True, timeout=90)
        if t.returncode != 0:
            raise ValueError("新内核对现有配置校验失败："
                             + (t.stdout + t.stderr).decode("utf-8", "ignore").strip()[:200])
    except subprocess.TimeoutExpired:
        raise ValueError("新内核配置校验超时")
    backup = MIHOMO_BIN + ".bak"
    try:
        shutil.copy2(MIHOMO_BIN, backup)
    except OSError:
        backup = ""
    os.replace(tmp_bin, MIHOMO_BIN)
    ok, err = systemctl("restart", "mihomo")
    time.sleep(2)
    if not ok or not unit_active("mihomo"):
        if backup:
            os.replace(backup, MIHOMO_BIN)
        systemctl("restart", "mihomo")
        raise ValueError("新内核启动失败，已回滚：%s" % (err or "服务未运行"))
    try:
        os.remove(tmp_gz)
    except Exception:
        pass
    _CORE_BIN_CACHE.update(ts=0, ver="")
    m = re.search(r"v(\d+\.\d+\.\d+)", out)
    return {"version": m.group(1) if m else ""}


# ------------------------------------------------------- airport storage ---
def store_path(aid):
    return os.path.join(STORE_DIR, "%s.json" % aid)


def load_store(aid):
    p = store_path(aid)
    if not os.path.exists(p):
        return None
    try:
        with open(p, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


def save_store(aid, obj):
    os.makedirs(STORE_DIR, exist_ok=True)
    path = store_path(aid)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False)
        f.flush()
        try:
            os.fsync(f.fileno())
        except OSError:
            pass
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)          # 原子替换：写一半断电也不会留下坏缓存


def rebuild_providers(conf):
    """把各机场缓存渲染成 provider yaml；多机场时节点名加机场前缀"""
    os.makedirs(PROVIDER_DIR, exist_ok=True)
    enabled = [a for a in conf.get("airports", []) if a.get("enabled", True) and load_store(a["id"])]
    multi = len(enabled) > 1
    out = []
    for a in conf.get("airports", []):
        key = provider_key(a["id"])
        path = os.path.join(PROVIDER_DIR, "%s.yaml" % key)
        st = load_store(a["id"])
        if not a.get("enabled", True) or not st:
            if os.path.exists(path):
                os.remove(path)
            continue
        prefix = ("%s · " % a.get("name", "")) if multi else ""
        if st.get("kind") == "clash":
            text = prefix_block_names(st.get("data") or "", prefix)
        else:
            proxies = []
            for p in st.get("data") or []:
                q = dict(p)
                q["name"] = prefix + str(q.get("name"))
                proxies.append(q)
            text = proxies_to_yaml(proxies)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        out.append((key, count_block_nodes(text)))
    return out


def _first_error(text):
    for line in (text or "").splitlines():
        if "error" in line.lower():
            return line.strip()[:300]
    lines = [l for l in (text or "").splitlines() if l.strip()]
    return lines[-1][:300] if lines else "未知错误"


def config_test():
    if not os.path.exists(MIHOMO_BIN):
        return True, ""
    try:
        p = subprocess.run([MIHOMO_BIN, "-t", "-d", MIHOMO_DIR], capture_output=True, timeout=60)
        return p.returncode == 0, (p.stdout + p.stderr).decode("utf-8", "ignore")
    except Exception as e:
        return True, str(e)


def _patch_airport(aid, fields, drop=()):
    """只改某个机场的几个字段：锁内重新读配置再合并，避免用几十秒前的旧配置
    覆盖掉期间别人改的密码/设置"""
    with _conf_lock:
        c = load_conf()
        ap = find_airport(c, aid)
        if ap is None:
            return None
        ap.update(fields)
        for k in drop:
            ap.pop(k, None)
        save_conf(c)
        return ap


def update_airport(conf, airport, restart=True):
    url = (airport.get("url") or "").strip()
    if not url:
        raise ValueError("订阅地址为空")
    body, hdrs = fetch_subscription(url)          # 可能耗时几十秒，期间不改配置
    parsed = convert_subscription(body)
    parsed["fetched_at"] = int(time.time())
    info = _parse_userinfo(hdrs)
    fields = {"node_count": parsed["count"], "updated_at": int(time.time()), "error": ""}
    if info:
        for k in ("upload", "download", "total", "expire", "title"):
            if k in info:
                fields[k] = info[k]
        fields["subinfo_at"] = int(time.time())
    save_store(airport["id"], parsed)
    _patch_airport(airport["id"], fields)
    conf = load_conf()
    backup = None
    if os.path.exists(MIHOMO_CONFIG):
        try:
            with open(MIHOMO_CONFIG, "r", encoding="utf-8", errors="ignore") as f:
                backup = f.read()
        except OSError:
            backup = None
    provs = rebuild_providers(conf)
    write_mihomo_config(conf, provs)
    ok, out = config_test()
    if not ok:
        # 新订阅生成的配置不合格：回滚到上一份可用配置，别让内核下次重启起不来
        if backup is not None:
            try:
                tmp = MIHOMO_CONFIG + ".tmp"
                with open(tmp, "w", encoding="utf-8") as f:
                    f.write(backup)
                os.replace(tmp, MIHOMO_CONFIG)
            except OSError:
                pass
        msg = "节点校验失败：" + _first_error(out)
        _patch_airport(airport["id"], {"error": msg})
        raise ValueError(msg)
    if restart:
        systemctl("restart", "mihomo")
    return {"node_count": parsed["count"], "format": parsed["kind"],
            "rule_count": parsed.get("rule_count", 0)}


# -------------------------------------------------------- config generate --
def airport_rule_list(conf):
    """按机场顺序合并订阅自带规则，出口统一改写为 PROXY，去重

    结果按缓存文件 mtime 缓存：首页/状态每十几秒会读一次，不必反复改写 500+ 条规则。
    """
    out, seen = [], set()
    for a in conf.get("airports", []):
        if not a.get("enabled", True):
            continue
        for r in _cached_rules(a["id"]):
            if not r or r in seen:
                continue
            seen.add(r)
            out.append(r)
    return out


_rule_cache = {}


def _cached_rules(aid):
    p = store_path(aid)
    try:
        st = os.stat(p)
        key = (st.st_mtime_ns, st.st_size)
    except OSError:
        return []
    hit = _rule_cache.get(str(aid))
    if hit and hit[0] == key:
        return hit[1]
    rules = []
    for raw in (load_store(aid) or {}).get("rules") or []:
        r = rewrite_rule(raw)
        if r:
            rules.append(r)
    _rule_cache[str(aid)] = (key, rules)
    return rules


def build_mihomo_config(conf, providers):
    out = ["mixed-port: %d" % int(conf["proxy_port"]),
           "allow-lan: true", "bind-address: '*'", "mode: rule", "log-level: info",
           "ipv6: false", "unified-delay: true", "tcp-concurrent: true",
           # 1.19.x 起 global-client-fingerprint 已移除，写了会让内核每次启动都报 error
           "find-process-mode: 'off'",
           "external-controller: 127.0.0.1:%d" % int(conf["api_port"]),
           "secret: %s" % json.dumps(conf["secret"]),
           "profile:", "  store-selected: true", "  store-fake-ip: true", "",
           "dns:", "  enable: true", "  ipv6: false", "  enhanced-mode: fake-ip",
           "  fake-ip-range: 198.18.0.1/16", "  fake-ip-filter:",
           "    - '*.lan'", "    - '*.local'",
           "  default-nameserver: [223.5.5.5, 119.29.29.29]",
           "  nameserver: [223.5.5.5, 119.29.29.29, https://doh.pub/dns-query]",
           "  proxy-server-nameserver: [223.5.5.5, 119.29.29.29]", ""]
    if providers:
        out.append("proxy-providers:")
        for key, _n in providers:
            out += ["  %s:" % key, "    type: file", "    path: ./providers/%s.yaml" % key,
                    "    health-check:", "      enable: true",
                    "      url: %s" % TEST_URL, "      interval: 300"]
        out += ["", "proxy-groups:", "  - name: PROXY", "    type: select",
                "    use: [%s]" % ", ".join(k for k, _ in providers), "    proxies: [DIRECT]"]
    else:
        out += ["proxy-groups:", "  - name: PROXY", "    type: select", "    proxies: [DIRECT]"]
    out += ["", "rules:",
            "  - DOMAIN-SUFFIX,lan,DIRECT", "  - DOMAIN-SUFFIX,local,DIRECT",
            "  - IP-CIDR,127.0.0.0/8,DIRECT,no-resolve", "  - IP-CIDR,10.0.0.0/8,DIRECT,no-resolve",
            "  - IP-CIDR,172.16.0.0/12,DIRECT,no-resolve", "  - IP-CIDR,192.168.0.0/16,DIRECT,no-resolve"]
    mode = conf.get("mode", "rule")
    if mode == "global":
        out.append("  - MATCH,PROXY")
        return "\n".join(out) + "\n"
    if mode == "direct":
        out.append("  - MATCH,DIRECT")
        return "\n".join(out) + "\n"
    if conf.get("rule_source") == "airport":
        for r in airport_rule_list(conf):
            out.append("  - %s" % r)
    out.append("  - GEOIP,CN,DIRECT")
    out.append("  - MATCH,PROXY")
    return "\n".join(out) + "\n"


def write_mihomo_config(conf, providers):
    os.makedirs(MIHOMO_DIR, exist_ok=True)
    os.makedirs(PROVIDER_DIR, exist_ok=True)
    tmp = MIHOMO_CONFIG + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(build_mihomo_config(conf, providers))
    os.replace(tmp, MIHOMO_CONFIG)


def refresh_config(conf, restart=True):
    provs = rebuild_providers(conf)
    write_mihomo_config(conf, provs)
    if restart:
        systemctl("restart", "mihomo")
    return provs


BASELINE_STAMP = os.path.join(CONF_DIR, ".baseline.stamp")


def _baseline_fingerprint(conf):
    """配置 + 各机场缓存的指纹：机场增删、订阅更新、开关或端口改动都会变"""
    parts = [str(conf.get("proxy_port")), str(conf.get("api_port")), str(conf.get("web_port")),
             str(conf.get("mode")), str(conf.get("rule_source")),
             str(conf.get("auto_update_hours")), str(len(conf.get("airports") or []))]
    for a in conf.get("airports") or []:
        p = store_path(a["id"])
        try:
            st = os.stat(p)
            parts.append("%s:%d:%d:%s" % (a["id"], st.st_mtime_ns, st.st_size, a.get("enabled", True)))
        except OSError:
            parts.append("%s:-" % a["id"])
    return hashlib.sha256("|".join(parts).encode("utf-8")).hexdigest()


def _stamp_read():
    try:
        with open(BASELINE_STAMP, "r", encoding="utf-8") as f:
            fp, _, mt = f.read().strip().partition(" ")
        return fp, int(mt) if mt else 0
    except Exception:
        return "", 0


def _stamp_write(fp):
    try:
        st = os.stat(MIHOMO_CONFIG)
        tmp = BASELINE_STAMP + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            f.write("%s %d" % (fp, st.st_mtime_ns))
        os.replace(tmp, BASELINE_STAMP)
    except Exception:
        pass


def ensure_baseline(conf):
    """按磁盘上的机场缓存重建 mihomo 配置。

    只在「机场/订阅/端口等指纹变了」或「config.yaml 被改过」时重建：指纹没变就直接返回，
    启动时省掉整份 YAML 的渲染与落盘（机场多、节点上千时这一项要几十毫秒）。
    """
    os.makedirs(PROVIDER_DIR, exist_ok=True)
    os.makedirs(STORE_DIR, exist_ok=True)
    try:
        fp = _baseline_fingerprint(conf)
        if os.path.exists(MIHOMO_CONFIG):
            old_fp, old_mt = _stamp_read()
            try:
                cur_mt = os.stat(MIHOMO_CONFIG).st_mtime_ns
            except OSError:
                cur_mt = 0
            if old_fp == fp and cur_mt == old_mt:
                return                      # 缓存未变：跳过整份重建
        write_mihomo_config(conf, rebuild_providers(conf))
        _stamp_write(fp)
    except Exception:
        if not os.path.exists(MIHOMO_CONFIG):
            write_mihomo_config(conf, [])


def auto_update_loop():
    while True:
        time.sleep(300)
        try:
            # 顺手清理过期会话与登录失败记录，避免长期运行内存慢慢涨
            now = time.time()
            dead = [k for k, v in list(_sessions.items()) if v <= now]
            for k in dead:
                _sessions.pop(k, None)
            if dead:
                save_sessions()
            for ip in [ip for ip, v in list(_login_fail.items()) if now - (v[1] or 0) > 1800]:
                _login_fail.pop(ip, None)
        except Exception:
            pass
        try:
            conf = load_conf()
            hours = float(conf.get("auto_update_hours") or 0)
            if hours <= 0:
                continue
            changed = False
            for a in list(conf.get("airports", [])):
                if not a.get("enabled", True):
                    continue
                if time.time() - float(a.get("updated_at") or 0) < hours * 3600:
                    continue
                try:
                    update_airport(conf, a, restart=False)
                    changed = True
                except Exception as e:
                    _patch_airport(a["id"], {"error": str(e)})
            conf = load_conf()
            rebuild_providers(conf)
            if changed:
                systemctl("restart", "mihomo")
        except Exception:
            pass


# ------------------------------------------------------------------ http ---
_INDEX_CACHE = {"key": None, "raw": None, "gz": None, "etag": ""}


class Handler(BaseHTTPRequestHandler):
    server_version = "webclash/" + APP_VERSION
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt, *args):
        pass

    def handle_one_request(self):
        """浏览器提前断开、端口扫描、keep-alive 超时属于常态，不让它们打整段 traceback"""
        try:
            return super().handle_one_request()
        except (ConnectionResetError, BrokenPipeError, socket.timeout, TimeoutError):
            self.close_connection = True

    # 奇怪客户端/插件偶尔会发出语法错误的请求行（方法字段被拼成 "[]{GET}" 这类），
    # 默认会回一张 Python 原始 501 错误页。这里改成给一张会自动跳回登录页的页面，
    # 并把原始请求行记进面板日志，方便排查是谁发的。
    FALLBACK_PAGE = (
        "<!DOCTYPE html><html lang=\"zh\"><head><meta charset=\"utf-8\">"
        "<title>WebClash</title><style>"
        "body{margin:0;height:100vh;display:flex;align-items:center;justify-content:center;"
        "background:#0b0f14;color:#cbd5e1;font:15px/1.7 system-ui,-apple-system,'Segoe UI',sans-serif}"
        ".box{background:#141b24;border:1px solid #222e3c;border-radius:14px;padding:26px 30px;"
        "max-width:430px;text-align:center}h1{font-size:17px;margin:0 0 10px;color:#e2e8f0}"
        "p{margin:6px 0 0;color:#8fa3b8;font-size:13px}"
        "a{display:inline-block;margin-top:16px;padding:9px 18px;border-radius:9px;"
        "background:#3b82f6;color:#fff;text-decoration:none;font-size:13px}"
        "</style></head><body><div class=\"box\"><h1>这个请求没能被识别</h1>"
        "<p>浏览器发出的请求格式异常（方法字段无效），正在返回登录页。</p>"
        "<a href=\"/\">返回 WebClash</a></div>"
        "<script>setTimeout(function(){location.replace('/')},1800)</script>"
        "</body></html>")

    def send_error(self, code, message=None, explain=None):
        if code == 501:
            try:
                req = "%s %s" % (getattr(self, "command", "?"), getattr(self, "path", "?"))
                print("%s [panel] 异常的请求方法，已回落到登录页：%r" % (
                    time.strftime("%Y-%m-%d %H:%M:%S"), req[:120]), flush=True)
                body = self.FALLBACK_PAGE.encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.send_header("Connection", "close")
                self.end_headers()
                if (getattr(self, "command", "") or "").upper() != "HEAD":
                    self.wfile.write(body)
                self.close_connection = True
                return
            except Exception:
                pass
        return super().send_error(code, message, explain)

    def do_HEAD(self):
        """监控/探测常用 HEAD：按可访问处理，但不回正文"""
        return self._send(200, b"", "text/html; charset=utf-8")

    def do_OPTIONS(self):
        return self._send(200, b"", "text/plain; charset=utf-8",
                          {"Allow": "GET, HEAD, POST, OPTIONS"})

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        extra = dict(extra or {})
        if "Cache-Control" not in extra:          # 允许页面自己决定缓存策略
            self.send_header("Cache-Control", "no-store")
        for k, v in extra.items():
            self.send_header(k, v)
        self.end_headers()
        try:
            self.wfile.write(body)
        except Exception:
            pass

    def _json_body(self):
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if n <= 0:
                return {}
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return {}

    def _authed(self):
        cookie = self.headers.get("Cookie") or ""
        for part in cookie.split(";"):
            k, _, v = part.strip().partition("=")
            if k == "wc_session" and v:
                exp = _sessions.get(sess_key(v))
                if exp and exp > time.time():
                    return True
        return False

    def _require(self):
        if self._authed():
            return True
        self._send(401, {"ok": False, "error": "未登录"})
        return False

    def do_GET(self):
        path = urllib.parse.urlsplit(self.path).path
        if path in ("/", "/index.html"):
            return self._serve_index()
        if path in ("/favicon.svg", "/favicon.ico"):
            body = FAVICON_SVG.encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "image/svg+xml")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "public, max-age=86400")
            self.end_headers()
            self.wfile.write(body)
            return
        if path == "/api/logout":
            # 浏览器直接打开这个地址（地址栏/书签/第三方跳转）也能正常退出，而不是报错
            cookie = self.headers.get("Cookie") or ""
            for part in cookie.split(";"):
                k, _, v = part.strip().partition("=")
                if k == "wc_session" and v:
                    _sessions.pop(sess_key(v), None)
            save_sessions()
            self.send_response(302)
            self.send_header("Location", "/")
            self.send_header("Set-Cookie", "wc_session=; Path=/; HttpOnly; Max-Age=0")
            self.send_header("Content-Length", "0")
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return
        if path.startswith("/api/"):
            if path == "/api/ping":
                return self._send(200, {"ok": True, "version": APP_VERSION, "app": APP_NAME})
            if not self._require():
                return
            try:
                return self._api_get(path)
            except urllib.error.HTTPError as e:
                return self._send(200, {"ok": False, "error": "内核接口错误: HTTP %s" % e.code})
            except Exception as e:
                return self._send(200, {"ok": False, "error": str(e)})
        return self._send(404, {"ok": False, "error": "not found"})

    def do_POST(self):
        path = urllib.parse.urlsplit(self.path).path
        # 关键：任何接口都先把请求体读干净。
        # 早退分支（如 /api/logout、未登录 401、404）若不读体，剩下的 "{}" 会留在
        # keep-alive 连接里，浏览器复用它发下一个请求时请求行就变成 "{}GET /"，
        # 解析成非法方法 → 用户看到错误页（这就是"退出登录后报错"的真正原因）。
        body = self._json_body()
        if path == "/api/login":
            conf = load_conf()
            # 单管理员：只凭密码登录（username 字段保留兼容，但不再校验）
            pw = str(body.get("password") or "")
            if hash_pass(pw, conf["pass_salt"]) != conf["pass_sha256"] and pw.strip() != pw:
                pw = pw.strip()                 # 复制粘贴常带首尾空白，一并容忍
            if hash_pass(pw, conf["pass_salt"]) == conf["pass_sha256"]:
                _login_fail.pop(self.client_address[0], None)
                token = _token_hex(24)
                _sessions[sess_key(token)] = time.time() + SESSION_TTL
                save_sessions()
                return self._send(200, {"ok": True}, extra={
                    "Set-Cookie": "wc_session=%s; Path=/; HttpOnly; Max-Age=43200; SameSite=Lax" % token})
            ip = self.client_address[0]
            n, _t = _login_fail.get(ip, [0, 0])
            if n >= 6:
                time.sleep(3)                      # 连续试错：放慢节奏，挡住暴力猜解
            _login_fail[ip] = [n + 1, time.time()]
            return self._send(200, {"ok": False, "error": "密码错误"})
        if path == "/api/logout":
            cookie = self.headers.get("Cookie") or ""
            for part in cookie.split(";"):
                k, _, v = part.strip().partition("=")
                if k == "wc_session" and v:
                    _sessions.pop(sess_key(v), None)
            save_sessions()
            return self._send(200, {"ok": True}, extra={
                "Set-Cookie": "wc_session=; Path=/; HttpOnly; Max-Age=0"})
        if not path.startswith("/api/"):
            return self._send(404, {"ok": False, "error": "not found"})
        if not self._require():
            return
        try:
            return self._api_post(path, body)
        except urllib.error.HTTPError as e:
            return self._send(200, {"ok": False, "error": "内核接口错误: HTTP %s" % e.code})
        except Exception as e:
            return self._send(200, {"ok": False, "error": str(e)})

    def _serve_index(self):
        path = os.path.join(STATIC_DIR, "index.html")
        if not os.path.exists(path):
            return self._send(500, {"ok": False, "error": "缺少前端文件"})
        # 首次读取后缓存到内存（含 gzip 版本），60KB 的页面压到 17KB，刷新走 304
        try:
            st = os.stat(path)
            key = (st.st_mtime_ns, st.st_size)
        except OSError:
            key = None
        cache = _INDEX_CACHE
        if cache.get("key") != key or cache.get("raw") is None:
            with open(path, "rb") as f:
                raw = f.read()
            import gzip
            cache.update(key=key, raw=raw, gz=gzip.compress(raw, 6), etag='W/"%x-%x"' % (len(raw), st.st_mtime_ns))
        etag = cache["etag"]
        if (self.headers.get("If-None-Match") or "") == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "no-cache")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        body = cache["raw"]
        extra = {"ETag": etag, "Cache-Control": "no-cache", "Vary": "Accept-Encoding"}
        if "gzip" in (self.headers.get("Accept-Encoding") or "").lower():
            body = cache["gz"]
            extra["Content-Encoding"] = "gzip"
        return self._send(200, body, "text/html; charset=utf-8", extra)

    def _current_selection(self):
        proxies = api("GET", "/proxies/PROXY", timeout=2)
        return (proxies.get("now") or "")

    def _api_get(self, path):
        conf = load_conf()
        if path == "/api/state":
            core_version = ""
            try:
                core_version = _core_api_version()          # 5 秒缓存，避免每次轮询都问内核
            except Exception:
                core_version = ""
            airports = conf.get("airports", [])
            info = {"ok": True,
                    # 内核接口能应答就是运行中，否则再问一次 systemd（少一次子进程）
                    "running": bool(core_version) or (not core_version and unit_active("mihomo")),
                    "version": APP_VERSION, "proxy_port": conf["proxy_port"],
                    "web_port": conf["web_port"], "mode": conf.get("mode", "rule"),
                    "auto_update_hours": conf.get("auto_update_hours", 6),
                    "rule_source": conf.get("rule_source", "builtin"),
                    "rule_count": len(airport_rule_list(conf)) if conf.get("rule_source") == "airport" else 0,
                    "admin_user": conf["admin_user"], "core_version": core_version,
                    "core_bin": core_bin_version(),
                    "core_arch": core_platform()[0],
                    "airport_count": len(airports),
                    "node_count": sum(int(a.get("node_count") or 0) for a in airports if a.get("enabled", True)),
                    "current": ""}
            try:
                conns = api("GET", "/connections", timeout=2)
                cl = conns.get("connections") or []
                info["connections"] = len(cl)
                info["upload"] = conns.get("uploadTotal") or sum((c.get("upload") or 0) for c in cl)
                info["download"] = conns.get("downloadTotal") or sum((c.get("download") or 0) for c in cl)
            except Exception:
                info["connections"] = -1
            try:
                info["current"] = self._current_selection()
            except Exception:
                pass
            return self._send(200, info)

        if path == "/api/core/version":
            cur, curv = core_local_version()
            _arch, _ = core_platform()
            out = {"ok": True, "current": cur, "latest": "", "has_update": False,
                   "asset": "", "url": "", "error": "", "arch": _arch,
                   "platform": "linux/" + _arch}
            # GitHub 查询要 1～2 秒，60 秒内复用上次结果，重复点击秒回
            now = time.time()
            if _CORE_LATEST_CACHE["data"] and now - _CORE_LATEST_CACHE["ts"] < 60:
                info = _CORE_LATEST_CACHE["data"]
                out["cached"] = True
            else:
                try:
                    info = core_latest()
                    _CORE_LATEST_CACHE.update(ts=now, data=info)
                except Exception as e:
                    out["error"] = "查询 GitHub 失败：%s" % str(e)[:160]
                    return self._send(200, out)
            out.update(latest=info["version"], asset=info["asset"], url=info["url"],
                       published=info["published"], arch=info["arch"],
                       platform=info["platform"])
            out["has_update"] = parse_ver(info["version"]) > curv
            return self._send(200, out)

        if path == "/api/core/mirrors":
            conf = load_conf()
            sel = conf.get("core_mirror") or "none"
            if sel != "auto" and sel not in [m[0] for m in GH_MIRRORS]:
                sel = "none"   # 老版本遗留的通道 id 已下线，回落直连
            out = {"ok": True, "mirrors": mirror_list(),
                   "selected": sel,
                   "asset": "", "error": ""}
            try:
                info = core_latest()
                out["asset"] = info.get("asset") or ""
                out["asset_url"] = info.get("url") or ""
            except Exception as e:
                out["error"] = "获取最新版信息失败，测速不可用：%s" % str(e)[:120]
            return self._send(200, out)

        if path == "/api/stats":
            return self._send(200, traffic_sample())

        if path == "/api/connections":
            data = api("GET", "/connections", timeout=6)
            items = []
            _conns = data.get("connections") or []
            _srcs = [(c.get("metadata") or {}).get("sourceIP") or "" for c in _conns]
            _names = resolve_hosts([x for x in _srcs if x])
            for c in _conns:
                md = c.get("metadata") or {}
                _sip = md.get("sourceIP") or ""
                items.append({
                    "id": c.get("id", ""),
                    "host": md.get("host") or (md.get("destinationIP") or ""),
                    "dest": "%s:%s" % (md.get("destinationIP") or "", md.get("destinationPort") or ""),
                    "network": md.get("network") or "",
                    "type": md.get("type") or "",
                    "source": _sip,
                    "source_port": md.get("sourcePort") or "",
                    "src_host": _names.get(_sip, "") or "",
                    "inbound": md.get("inboundName") or "",
                    "process_path": md.get("processPath") or "",
                    "process": md.get("processPath") or "",
                    "dport": md.get("destinationPort") or "",
                    "rule": (c.get("rule") or "") + ((" " + str(c.get("rulePayload"))) if c.get("rulePayload") else ""),
                    "chain": " → ".join(c.get("chains") or []),
                    "upload": c.get("upload") or 0,
                    "download": c.get("download") or 0,
                    "start": c.get("start") or "",
                })
            items.sort(key=lambda x: x["start"], reverse=True)
            return self._send(200, {"ok": True, "connections": items,
                                    "upload_total": data.get("uploadTotal") or 0,
                                    "download_total": data.get("downloadTotal") or 0})

        if path == "/api/rules":
            try:
                data = api("GET", "/rules", timeout=6).get("rules") or []
            except Exception as e:
                return self._send(200, {"ok": False, "error": str(e), "rules": []})
            rules = [{"type": r.get("type", ""), "payload": r.get("payload", ""),
                      "proxy": r.get("proxy", ""), "size": r.get("size", 0)} for r in data]
            return self._send(200, {"ok": True, "mode": conf.get("mode", "rule"),
                                    "rules": rules, "total": len(rules)})

        if path == "/api/nodes":
            provs, proxies = {}, {}
            try:
                provs = api("GET", "/providers/proxies").get("providers") or {}
                proxies = api("GET", "/proxies").get("proxies") or {}
            except Exception:
                pass
            nodes = []
            for a in conf.get("airports", []):
                if not a.get("enabled", True):
                    continue
                p = provs.get(provider_key(a["id"])) or {}
                for item in (p.get("proxies") or []):
                    nm = item.get("name")
                    if not nm:
                        continue
                    d = proxies.get(nm) or {}
                    hist = d.get("history") or []
                    nodes.append({"name": nm, "type": d.get("type") or item.get("type", ""),
                                  "delay": hist[-1].get("delay", 0) if hist else 0,
                                  "airport": a.get("name", ""), "airport_id": a["id"]})
            cur = ""
            try:
                cur = self._current_selection()
            except Exception:
                pass
            if not any(n["name"] == "DIRECT" for n in nodes):
                nodes.insert(0, {"name": "DIRECT", "type": "Direct", "delay": 0, "airport": "", "airport_id": 0})
            return self._send(200, {"ok": True, "group": "PROXY", "current": cur, "nodes": nodes})

        if path == "/api/sites":
            return self._send(200, {"ok": True, "sites": site_servers(), "proxy_port": conf["proxy_port"]})

        if path == "/api/airports":
            return self._send(200, {"ok": True, "airports": [
                {"id": a["id"], "name": a.get("name", ""), "url": a.get("url", ""),
                 "host": urllib.parse.urlsplit(a.get("url") or "").hostname or "",
                 "title": a.get("title", ""),
                 "upload": int(a.get("upload") or 0), "download": int(a.get("download") or 0),
                 "total": int(a.get("total") or 0), "expire": int(a.get("expire") or 0),
                 "enabled": bool(a.get("enabled", True)), "node_count": int(a.get("node_count") or 0),
                 "updated_at": a.get("updated_at", 0), "error": a.get("error", ""),
                 "rule_count": int((load_store(a["id"]) or {}).get("rule_count") or 0)}
                for a in conf.get("airports", [])]})

        if path == "/api/log":
            q = _q(urllib.parse.urlsplit(self.path).query)
            lines = int(q.get("lines", 150))
            out = []
            for f in ("/var/log/webclash/mihomo.log", "/var/log/webclash/panel.log"):
                if os.path.exists(f):
                    with open(f, "rb") as fh:
                        fh.seek(0, 2)
                        size = fh.tell()
                        fh.seek(max(0, size - 60000))
                        chunk = fh.read().decode("utf-8", "ignore").splitlines()
                    out.append("===== %s =====" % os.path.basename(f))
                    out.extend(chunk[-lines:])
            return self._send(200, {"ok": True, "log": "\n".join(out) or "(暂无日志)"})

        return self._send(404, {"ok": False, "error": "not found"})

    def _api_post(self, path, body):
        conf = load_conf()
        if path == "/api/select":
            name = str(body.get("name") or "")
            if not name:
                return self._send(200, {"ok": False, "error": "缺少节点名"})
            api("PUT", "/proxies/PROXY", {"name": name})
            return self._send(200, {"ok": True})

        if path == "/api/test":
            names = list(body.get("names") or [])
            if not names:
                try:
                    provs = api("GET", "/providers/proxies").get("providers") or {}
                    for a in conf.get("airports", []):
                        for x in ((provs.get(provider_key(a["id"])) or {}).get("proxies") or []):
                            if x.get("name"):
                                names.append(x["name"])
                except Exception:
                    pass

            def one(n):
                try:
                    r = api("GET", "/proxies/%s/delay?timeout=4000&url=%s" % (
                        urllib.parse.quote(n, safe=""), urllib.parse.quote(TEST_URL, safe="")), timeout=8)
                    return n, int(r.get("delay") or 0)
                except Exception:
                    return n, -1

            res = {}
            with _pool(12) as ex:
                for n, d in ex.map(one, names[:200]):
                    res[n] = d
            return self._send(200, {"ok": True, "results": res})

        if path == "/api/sitetest":
            keys = [str(k) for k in (body.get("keys") or []) if k]
            return self._send(200, {"ok": True, "results": site_test(keys)})

        if path == "/api/iptest":
            return self._send(200, {"ok": True, "result": exit_ip_test()})

        if path == "/api/connections/close":
            cid = str(body.get("id") or "")
            if not cid:
                return self._send(200, {"ok": False, "error": "缺少连接 ID"})
            api("DELETE", "/connections/" + urllib.parse.quote(cid, safe=""), timeout=6)
            return self._send(200, {"ok": True})

        if path == "/api/connections/closeall":
            api("DELETE", "/connections", timeout=6)
            return self._send(200, {"ok": True})

        if path == "/api/mode":
            mode = str(body.get("mode") or "rule").strip().lower()
            if mode not in ("rule", "global", "direct"):
                mode = "rule"
            with _conf_lock:
                c = load_conf()
                c["mode"] = mode
                save_conf(c)
            conf = load_conf()
            refresh_config(conf, restart=True)
            return self._send(200, {"ok": True, "mode": mode})

        if path == "/api/airports/save":
            aid = body.get("id")
            name = (body.get("name") or "").strip()
            url = (body.get("url") or "").strip()
            if not url.startswith(("http://", "https://")):
                return self._send(200, {"ok": False, "error": "订阅地址需以 http:// 或 https:// 开头"})
            if aid in (None, "", 0, "0"):
                ap = {"id": next_airport_id(conf), "name": name or ("机场%d" % next_airport_id(conf)),
                      "url": url, "enabled": True, "node_count": 0, "updated_at": 0, "error": ""}
                conf.setdefault("airports", []).append(ap)
                save_conf(conf)
            else:
                ap = find_airport(conf, aid)
                if ap is None:
                    return self._send(200, {"ok": False, "error": "机场不存在"})
                if name:
                    ap["name"] = name
                if url != ap.get("url"):
                    ap["url"] = url
                save_conf(conf)
            try:
                r = update_airport(conf, ap, restart=True)
            except Exception as e:
                _patch_airport(ap["id"], {"error": str(e)})
                return self._send(200, {"ok": False, "error": "订阅更新失败：%s" % e, "id": ap["id"]})
            return self._send(200, {"ok": True, "id": ap["id"], "airport": ap, "updated": r})

        if path == "/api/airports/update":
            ap = find_airport(conf, body.get("id"))
            if ap is None:
                return self._send(200, {"ok": False, "error": "机场不存在"})
            try:
                r = update_airport(conf, ap, restart=True)
            except Exception as e:
                _patch_airport(ap["id"], {"error": str(e)})
                return self._send(200, {"ok": False, "error": "订阅更新失败：%s" % e})
            return self._send(200, {"ok": True, "updated": r})

        if path == "/api/airports/delete":
            ap = find_airport(conf, body.get("id"))
            if ap is None:
                return self._send(200, {"ok": False, "error": "机场不存在"})
            with _conf_lock:
                c = load_conf()
                c["airports"] = [a for a in c.get("airports", []) if str(a["id"]) != str(ap["id"])]
                save_conf(c)
            conf = load_conf()
            try:
                os.remove(store_path(ap["id"]))
            except Exception:
                pass
            refresh_config(conf, restart=True)
            return self._send(200, {"ok": True})

        if path == "/api/airports/toggle":
            ap = find_airport(conf, body.get("id"))
            if ap is None:
                return self._send(200, {"ok": False, "error": "机场不存在"})
            enabled = bool(body.get("enabled", not ap.get("enabled", True)))
            _patch_airport(ap["id"], {"enabled": enabled})
            conf = load_conf()
            ap = find_airport(conf, body.get("id")) or ap
            refresh_config(conf, restart=True)
            return self._send(200, {"ok": True, "enabled": ap["enabled"]})

        if path == "/api/settings":
            changed_port = False
            changed_web = False
            # 先校验参数，通过了再动配置
            new_proxy = None
            if body.get("proxy_port") is not None:
                new_proxy = int(body["proxy_port"])
                if not (1 <= new_proxy <= 65535):
                    return self._send(200, {"ok": False, "error": "代理端口不合法"})
            new_web = None
            if body.get("web_port") is not None:
                new_web = int(body["web_port"])
                if not (1 <= new_web <= 65535):
                    return self._send(200, {"ok": False, "error": "Web 端口不合法"})
            new_auto = None
            if body.get("auto_update_hours") is not None:
                new_auto = max(0.0, float(body["auto_update_hours"]))

            old_rule_source = conf.get("rule_source", "builtin")
            want_src = body.get("rule_source")
            if want_src in ("builtin", "airport") and want_src != old_rule_source:
                with _conf_lock:
                    c = load_conf()
                    c["rule_source"] = want_src
                    save_conf(c)
                backup = None
                if os.path.exists(MIHOMO_CONFIG):
                    try:
                        with open(MIHOMO_CONFIG, "r", encoding="utf-8", errors="ignore") as f:
                            backup = f.read()
                    except OSError:
                        backup = None
                refresh_config(load_conf(), restart=False)
                ok, out = config_test()
                if not ok:
                    with _conf_lock:
                        c = load_conf()
                        c["rule_source"] = old_rule_source
                        save_conf(c)
                    if backup is not None:
                        try:
                            tmp = MIHOMO_CONFIG + ".tmp"
                            with open(tmp, "w", encoding="utf-8") as f:
                                f.write(backup)
                            os.replace(tmp, MIHOMO_CONFIG)
                        except OSError:
                            pass
                    return self._send(200, {"ok": False,
                                            "error": "机场规则校验失败，已回滚：" + _first_error(out)})
                systemctl("restart", "mihomo")

            with _conf_lock:
                c = load_conf()
                if new_proxy is not None and new_proxy != c["proxy_port"]:
                    c["proxy_port"] = new_proxy
                    changed_port = True
                if new_web is not None and new_web != c["web_port"]:
                    c["web_port"] = new_web
                    changed_web = True
                if new_auto is not None:
                    c["auto_update_hours"] = new_auto
                save_conf(c)
            conf = load_conf()
            refresh_config(conf, restart=True)
            if changed_web:
                # Web 端口要重启面板进程才生效：先把响应发出去，再延迟重启
                threading.Thread(target=_restart_self, daemon=True).start()
            return self._send(200, {"ok": True, "changed_port": changed_port,
                                    "changed_web_port": changed_web, "web_port": conf["web_port"]})

        if path == "/api/password":
            # 已登录即可改密：只需两次输入新密码；若前端仍带旧密码则顺手校验
            old = str(body.get("old") or "")
            new = str(body.get("new") or "")
            new2 = body.get("new2")
            new2 = str(new2 if new2 is not None else (body.get("confirm") or ""))
            with _conf_lock:
                cur = load_conf()  # 锁内重新读，确保拿到最新密码（不受并发请求影响）
                if old and hash_pass(old, cur["pass_salt"]) != cur["pass_sha256"]:
                    return self._send(200, {"ok": False, "error": "原密码不正确"})
                if len(new) < 6:
                    return self._send(200, {"ok": False, "error": "新密码至少 6 位"})
                if new2 and new2 != new:
                    return self._send(200, {"ok": False, "error": "两次输入的密码不一致"})
                cur["pass_sha256"] = hash_pass(new, cur["pass_salt"])
                save_conf(cur)
                # 回读校验，确认真的落盘了
                chk = load_conf()
                if chk.get("pass_sha256") != cur["pass_sha256"]:
                    return self._send(200, {"ok": False, "error": "密码保存失败，请重试"})
            return self._send(200, {"ok": True})

        if path == "/api/restart":
            ok, err = systemctl("restart", "mihomo")
            return self._send(200, {"ok": ok, "error": "" if ok else err})

        if path == "/api/core/mirrors/test":
            want = str(body.get("mirror") or "all")
            try:
                info = core_latest()
                if not info.get("url"):
                    return self._send(200, {"ok": False, "error": "最新版没有适配当前 CPU 的安装包"})
                ids = None if want == "all" else [want]
                results = probe_mirrors(info["url"], ids)
                for r in results:
                    r["name"] = mirror_name(r["id"])
                ok_n = len([r for r in results if r.get("ok")])
                return self._send(200, {"ok": True, "results": results, "version": info["version"],
                                        "usable": ok_n, "total": len(results)})
            except Exception as e:
                return self._send(200, {"ok": False, "error": "测速失败：%s" % str(e)[:160]})

        if path == "/api/core/mirror":
            mid = str(body.get("mirror") or "none")
            if mid != "auto" and mid not in [m[0] for m in GH_MIRRORS]:
                return self._send(200, {"ok": False, "error": "未知的下载通道"})
            with _conf_lock:
                cur = load_conf()
                cur["core_mirror"] = mid
                save_conf(cur)
            return self._send(200, {"ok": True, "mirror": mid,
                                    "name": "自动选择最快可用通道" if mid == "auto" else mirror_name(mid)})

        if path == "/api/core/update":
            try:
                info = core_latest()
            except Exception as e:
                return self._send(200, {"ok": False, "error": "查询最新版失败：%s" % str(e)[:160]})
            if not info.get("url"):
                _arch, _ = core_platform()
                return self._send(200, {"ok": False,
                                        "error": "最新版没有适配 linux/%s 的安装包" % _arch})
            cur, curv = core_local_version()
            if parse_ver(info["version"]) <= curv:
                return self._send(200, {"ok": False, "error": "当前已是最新版本 %s" % cur})

            conf = load_conf()
            mid = str(body.get("mirror") or conf.get("core_mirror") or "none")
            if mid != "auto" and mid not in [m[0] for m in GH_MIRRORS]:
                mid = "none"
            if mid == "auto":
                # 自动：并发测一遍，挑延迟最低的可用通道
                results = [r for r in probe_mirrors(info["url"]) if r.get("ok")]
                if not results:
                    return self._send(200, {"ok": False,
                                            "error": "所有加速通道当前都不可用，请稍后重试或改用直连"})
                results.sort(key=lambda r: r.get("ms") or 999999)
                mid = results[0]["id"]
            used = mid
            try:
                got = core_install(mirror_url(info["url"], mid), info["version"])
            except Exception as e:
                first_err = str(e)[:200]
                # 选定的通道失败：快速换一个当前可用的通道再试一次
                alt = [r for r in probe_mirrors(info["url"]) if r.get("ok") and r["id"] != mid]
                alt.sort(key=lambda r: r.get("ms") or 999999)
                if not alt:
                    return self._send(200, {"ok": False, "error": "%s 下载失败：%s" % (mirror_name(mid), first_err)})
                used = alt[0]["id"]
                try:
                    got = core_install(mirror_url(info["url"], used), info["version"])
                except Exception as e2:
                    return self._send(200, {"ok": False, "error": "%s 下载失败：%s；改用 %s 也失败：%s"
                                            % (mirror_name(mid), first_err, mirror_name(used), str(e2)[:160])})
            return self._send(200, {"ok": True, "version": got.get("version") or info["version"],
                                    "previous": cur, "mirror": used, "mirror_name": mirror_name(used)})

        return self._send(404, {"ok": False, "error": "not found"})


def _restart_self():
    """改了 Web 端口后延迟重启自身服务（先把响应吐给浏览器）"""
    time.sleep(1.5)
    systemctl("restart", "webclash")


def bootstrap_missing():
    """启动后补齐没有本地缓存的机场（例如从旧版迁移过来的）"""
    try:
        time.sleep(3)
        conf = load_conf()
        changed = False
        for a in list(conf.get("airports", [])):
            if a.get("url") and load_store(a["id"]) is None:
                try:
                    update_airport(conf, a, restart=False)
                    changed = True
                except Exception as e:
                    _patch_airport(a["id"], {"error": str(e)})
        if changed:
            systemctl("restart", "mihomo")
    except Exception:
        pass


def _boot_work(conf, need_baseline):
    """启动后的后台工作：重建配置 → 开自动更新与补齐线程（不挡端口监听）"""
    try:
        if need_baseline:
            ensure_baseline(conf)
    except Exception:
        pass
    threading.Thread(target=auto_update_loop, daemon=True).start()
    threading.Thread(target=bootstrap_missing, daemon=True).start()


def main():
    load_sessions()
    conf = load_conf()
    # 没有内核配置时先同步补一份（否则 mihomo 起不来），其余情况一律放到后台：
    # 端口先监听，浏览器能立刻打开面板，配置重建与后台线程随后完成。
    need_baseline = not os.path.exists(MIHOMO_CONFIG)
    if need_baseline:
        ensure_baseline(conf)
    port = int(conf["web_port"])
    class Server(ThreadingHTTPServer):
        request_queue_size = 64

        def handle_error(self, request, client_address):
            import sys
            exc = sys.exc_info()[1]
            if isinstance(exc, (ConnectionResetError, BrokenPipeError, socket.timeout, TimeoutError)):
                return                      # 客户端断开：静默
            line = "%s [panel] 请求处理异常 %s: %s" % (
                time.strftime("%Y-%m-%d %H:%M:%S"), exc.__class__.__name__, exc)
            print(line, flush=True)

    srv = Server(("0.0.0.0", port), Handler)
    srv.daemon_threads = True
    print("%s %s listening on 0.0.0.0:%d (mihomo mixed-port %d)" % (
        APP_NAME, APP_VERSION, port, conf["proxy_port"]), flush=True)
    threading.Thread(target=_boot_work, args=(conf, not need_baseline), daemon=True).start()
    srv.serve_forever()


if __name__ == "__main__":
    main()
