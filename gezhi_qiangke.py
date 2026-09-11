#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gezhi-qiangke  智慧校园云平台 (edu.gezhi.fj.cn) 抢课脚本

用法:
  python gezhi_qiangke.py login                 # 账号+密码+验证码登录 (PC UA), 保存 cookie.txt
  python gezhi_qiangke.py wxlogin               # PC 微信扫码登录, 保存 cookie.txt
  python gezhi_qiangke.py cookie                # 手动粘贴抓包 cookie, 保存 cookie.txt
  python gezhi_qiangke.py courses               # 课程搜集: 列出所有可选课程 (planId / 余量 / 状态)
  python gezhi_qiangke.py info  --plan 3212     # 某门课的详情
  python gezhi_qiangke.py grab  --plan 3212     # 无限刷报名
      --interval 0.1      每次请求间隔秒 (0 = 不停刷)
      --threads 3         并发线程数
      --max 0             最大尝试次数, 0 = 无限
      --stop-on-full      名额满时停止 (默认继续刷, 等别人退课)
      --cookie-file F     指定 cookie 文件, 可多账号同时刷

课程链接: http://edu2.gezhi.fj.cn/index.html?a=0#/education/{schoolId}/elective/class_info/{planId}/{type}
  例: .../#/education/1812/elective/class_info/3212/apply  ->  schoolId=1812, planId=3212

接口 (从站点前端 bundle 里挖出来的真实路径):
  课程列表 POST /school/elective/plan/apply/list.json  schoolId, rowStart, rowCount
  课程详情 POST /school/elective/plan/info.json        schoolId, planId
  报名     POST /school/elective/plan/apply/add.json   schoolId, planId[, studentId, applyDesc]
  撤销     POST /school/elective/plan/apply/cancel.json
  已选课   POST /school/elective/plan/student/list.json
  前端用 axios, 2xx = 成功("申请成功"), 非 2xx = 失败(错误体里的 message 直接弹提示)
"""
import argparse
import json
import os
import re
import sys
import threading
import time
from datetime import datetime
from itertools import count

try:
    import requests
except ImportError:
    print("缺少 requests 库, 请先执行: pip install requests")
    sys.exit(1)

BASE = "http://edu.gezhi.fj.cn"

# 真实接口 (来自站点前端 bundle /static_u/js/app.*.js 及选修课 chunk)
API_LIST = "/school/elective/plan/apply/list.json"
API_INFO = "/school/elective/plan/info.json"
API_APPLY = "/school/elective/plan/apply/add.json"

UA_PC = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
         "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36")

UA_MOBILE = ("Mozilla/5.0 (Linux; Android 16; PLQ110 Build/BP2A.250605.015; wv) "
             "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/151.0.7922.199 "
             "Mobile Safari/537.36 MMWEBID/347 REV/89918ef4d19865ac6236e9f77c99567b0ec6d85b "
             "MicroMessenger/8.0.70.3060(0x28004652) WeChat/arm64 Weixin NetType/WIFI "
             "Language/en ABI/arm64")

COOKIE_FILE = "cookie.txt"
CAPTCHA_FILE = "captcha.jpg"
DEFAULT_LINK = "http://edu2.gezhi.fj.cn/index.html?a=0#/education/1812/elective/class_info/3212/apply"

WX_APPID = "wx6a96973b111f119a"
WX_REDIRECT = "http://edu.gezhi.fj.cn/login/console/doauth.html?backUrl=/school_card"
QR_PAGE_FILE = "wx_qr.jpg"

LOGIN_MARKERS = ("密码登录", "userAccount", "login/console/login.json")

# 后端错误码 -> 判定. 用 multipart 时后端返回 JSON {"errCode":..,"message":..},
# 按码判定比按文案关键词可靠. 没收录的码会退回关键词匹配.
ERRCODE_MAP = {
    "23011204": "NOT_OPEN",   # 当前选修班未开始开放报名, 请按时报名
}

OK_WORDS = ("成功",)
FULL_WORDS = ("已满", "人数已满", "名额已满", "已选满", "满员", "人数上限")
DONE_WORDS = ("已报名", "已申请", "重复", "不能重复", "已选此课")
DEAD_WORDS = ("未登录", "请登录", "重新登录", "登录已过期", "未授权", "登录失效")
# 报名还没开始 -> 继续刷 (这才是抢课的意义), 别当"已截止"停掉
NOT_OPEN_WORDS = ("未开始", "不在报名时间", "尚未开始", "还未开始", "未到报名时间")
OVER_WORDS = ("已截止", "报名结束", "已结束", "已过期", "报名已结束")


def now():
    return datetime.now().strftime("%H:%M:%S")


def cleanup_images():
    for f in (CAPTCHA_FILE, QR_PAGE_FILE):
        try:
            if os.path.exists(f):
                os.remove(f)
        except OSError:
            pass


def parse_link(link):
    """从课程链接里提取 schoolId 和 planId"""
    m = re.search(r"#/education/(\d+)/elective/class_info/(\d+)", link or "")
    if not m:
        return None, None
    return m.group(1), m.group(2)


def mobile_session(cookie):
    s = requests.Session()
    # 逐项对齐微信内前端 axios 实际发出的请求头 (它不发 X-Requested-With)
    s.headers.update({
        "User-Agent": UA_MOBILE,
        "Referer": BASE + "/index.html?a=0",
        "Origin": BASE,
        "Accept": "application/json, text/plain, */*",
        "Accept-Encoding": "gzip, deflate",
        "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8,zh;q=0.7",
        "Connection": "keep-alive",
    })
    if cookie:
        s.headers["Cookie"] = cookie
    return s


def form_data(d):
    """前端用 FormData 提交, 所以这里发 multipart/form-data (不是 urlencoded)"""
    return {k: (None, str(v)) for k, v in d.items()}


def api_post(session, path, data, timeout=10):
    """POST multipart 表单, 返回 (status_code, 解析后的数据或原文)"""
    r = session.post(BASE + path, files=form_data(data), timeout=timeout,
                     allow_redirects=False)
    text = r.text
    try:
        return r.status_code, json.loads(text)
    except ValueError:
        return r.status_code, text


def as_text(data, limit=1000):
    """响应的原文: JSON 转回文本, 太长就截断"""
    if isinstance(data, (dict, list)):
        text = json.dumps(data, ensure_ascii=False)
    else:
        text = str(data)
    text = text.strip()
    if limit and len(text) > limit:
        return text[:limit] + " ...(共 %d 字符, 已截断)" % len(text)
    return text


def err_text(data):
    """把错误响应变成人能看的一句话. 后端报错会返回 HTML 错误页, 形如:
    <div class="am-g">错误码：23011204</div><div class="am-g">当前选修班未开始开放报名...</div>
    """
    if isinstance(data, dict):
        for k in ("message", "msg", "error", "errorMessage"):
            if data.get(k):
                m = str(data[k])
                if data.get("errCode"):
                    return "错误码 %s: %s" % (data["errCode"], m)
                return m
    text = str(data)
    if "错误码" in text or "<html" in text.lower():
        parts = []
        for p in re.findall(r'<div class="am-g">(.*?)</div>', text, re.S):
            p = re.sub(r"<[^>]+>", "", p).replace("&nbsp;", "").strip()
            # 错误页会顺带打印 Java 对象 toString, 如 com.qun.user.base.model.JsonResult@3cde10cb
            if p and not re.match(r"^[\w.]+@[0-9a-f]{4,}$", p):
                parts.append(p)
        if parts:
            return " | ".join(parts)
    return " ".join(text.split())[:200]


def check_login(session):
    r = session.get(BASE + "/index.html?a=0", timeout=10)
    return not any(m in r.text for m in LOGIN_MARKERS)


def save_cookie(session):
    cookie = "; ".join("%s=%s" % (c.name, c.value) for c in session.cookies)
    with open(COOKIE_FILE, "w", encoding="utf-8") as f:
        f.write(cookie + "\n")
    return cookie


def load_cookie(path):
    if not os.path.exists(path):
        return ""
    raw = open(path, "r", encoding="utf-8").read().strip()
    raw = re.sub(r"^Cookie:\s*", "", raw, flags=re.I)
    return raw.replace("\n", " ").strip()


# ---------------------------------------------------------------- login (PC 账密)

def cmd_login(args):
    s = requests.Session()
    s.headers.update({"User-Agent": UA_PC, "Referer": BASE + "/index.html?a=0"})

    print("[1] 打开登录页, 获取会话...")
    s.get(BASE + "/index.html?a=0", timeout=10)

    print("[2] 下载图形验证码...")
    r = s.get(BASE + "/code/show.json?%s" % time.time(), timeout=10)
    with open(CAPTCHA_FILE, "wb") as f:
        f.write(r.content)
    print("    验证码已保存到 %s" % CAPTCHA_FILE)
    if sys.platform == "win32":
        try:
            os.startfile(CAPTCHA_FILE)
        except Exception:
            pass

    account = input("账号: ").strip()
    import getpass
    password = getpass.getpass("密码: ")
    code = input("验证码(看图片, 4位): ").strip()

    print("[3] 提交登录...")
    r = s.post(BASE + "/login/console/login.json",
               data={"userAccount": account, "password": password, "code": code},
               timeout=10)
    print("    响应: %s" % r.text[:300])

    if check_login(s):
        cookie = save_cookie(s)
        cleanup_images()
        print("[OK] 登录成功, cookie 已保存到 %s" % COOKIE_FILE)
        print("     %s" % cookie)
    else:
        print("[!!] 登录失败 (账号/密码/验证码错误?), 重新运行 login 再试")


def cmd_cookie(args):
    print("从微信里抓包 (Fiddler/Charles), 复制完整 Cookie 请求头粘贴:")
    raw = input("Cookie: ").strip()
    raw = re.sub(r"^Cookie:\s*", "", raw, flags=re.I)
    if not raw:
        print("[!!] 没输入任何内容")
        return
    with open(COOKIE_FILE, "w", encoding="utf-8") as f:
        f.write(raw + "\n")
    print("[OK] 已保存到 %s, 验证一下..." % COOKIE_FILE)

    s = mobile_session(raw)
    r = s.get(BASE + "/index.html?a=0", timeout=10)
    if "密码登录" in r.text:
        print("[!!] 这个 cookie 无效 (被跳到登录页). 重新抓包.")
    else:
        print("[OK] cookie 有效")


# ---------------------------------------------------------------- wxlogin (PC 微信扫码)

def cmd_wxlogin(args):
    """复刻 PC 登录页 WxLogin 组件的流程:
    qrconnect 页面拿 uuid -> 下载二维码 -> 本地打开 -> 长轮询扫码状态
    -> 确认后 wx_code 里拿到 code -> 带 code 请求 doauth.html 换登录态 cookie

    轮询错误码语义 (与微信扫码页 JS 一致, 别搞反):
      408 未扫码 | 404 已扫码待手机确认 | 405 已确认(code 在 wx_code)
      403 取消   | 402 失效 | 500 过期
    """
    import urllib.parse
    s = requests.Session()
    s.headers.update({"User-Agent": UA_PC})

    redirect_uri = urllib.parse.quote(WX_REDIRECT, safe="")
    # 不带 login_type=jssdk/self_redirect: 那种 iframe 流程 code 发给 iframe 跳转,
    # wx_code 恒空, 会误判成"扫完就过期". 直连流程 code 直接出现在 wx_code.
    qr_url = ("https://open.weixin.qq.com/connect/qrconnect?appid=%s&scope=snsapi_login"
              "&redirect_uri=%s&state=" % (WX_APPID, redirect_uri))

    print("[1] 请求微信扫码页...")
    r = s.get(qr_url, timeout=15)
    m = re.search(r"/connect/qrcode/([A-Za-z0-9_=-]+)", r.text)
    if not m:
        print("[!!] 没拿到二维码 uuid, 微信页面结构可能变了")
        return
    uuid = m.group(1)
    print("    uuid = %s" % uuid)

    print("[2] 下载二维码...")
    r = s.get("https://open.weixin.qq.com/connect/qrcode/" + uuid, timeout=15)
    with open(QR_PAGE_FILE, "wb") as f:
        f.write(r.content)
    print("    二维码已保存到 %s" % QR_PAGE_FILE)
    if sys.platform == "win32":
        try:
            os.startfile(QR_PAGE_FILE)
        except Exception:
            pass
    print("\n>>> 请用微信扫描弹出的二维码并确认登录 <<<\n")

    print("[3] 等待扫码 (长轮询, 最多约5分钟)...")
    code = ""
    deadline = time.time() + 300
    last_errcode = None
    while time.time() < deadline:
        # 扫码后带 last=404 快速重试, 与微信扫码页自身逻辑一致
        last_param = "&last=%s" % last_errcode if last_errcode in ("404", "403") else ""
        try:
            r = s.get("https://lp.open.weixin.qq.com/connect/l/qrconnect?uuid=%s%s&_=%d"
                      % (uuid, last_param, int(time.time() * 1000)), timeout=35)
        except requests.RequestException:
            continue
        m_code = re.search(r"wx_code='([^']*)'", r.text)
        m_err = re.search(r"wx_errcode=(\d+)", r.text)
        errcode = m_err.group(1) if m_err else "?"
        if m_code and m_code.group(1):
            code = m_code.group(1)
            break
        if errcode != last_errcode:
            last_errcode = errcode
            if errcode == "408":
                print("    等待扫码...")
            elif errcode == "404":
                print("    已扫码, 请在手机上点击确认登录...")
            elif errcode == "403":
                print("    登录被取消, 重新运行 wxlogin")
                return
            elif errcode == "402":
                print("    二维码已失效, 重新运行 wxlogin")
                return
            elif errcode == "500":
                print("    二维码已过期, 重新运行 wxlogin")
                return
            else:
                print("    状态码 %s, 继续等待..." % errcode)
        time.sleep(0.1 if errcode == "404" else 2)
    if not code:
        print("[!!] 超时未扫码")
        return
    print("    拿到微信 code: %s..." % code[:20])

    print("[4] 用 code 走 doauth 换登录态...")
    s.get(BASE + "/index.html?a=0", timeout=10)
    doauth = ("http://edu.gezhi.fj.cn/login/console/doauth.html"
              "?backUrl=/school_card&code=%s&state=" % code)
    r = s.get(doauth, timeout=15, allow_redirects=True)
    print("    doauth 响应: HTTP %s, 最终 URL: %s" % (r.status_code, r.url[:80]))

    if check_login(s):
        cookie = save_cookie(s)
        cleanup_images()
        print("[OK] 扫码登录成功, cookie 已保存到 %s" % COOKIE_FILE)
        print("     %s" % cookie)
    else:
        print("[!!] 登录态验证失败. 响应片段:")
        print("     %s" % r.text[:300].replace("\n", " "))


# ---------------------------------------------------------------- courses / info

def need_cookie(args):
    cookie = load_cookie(args.cookie_file)
    if not cookie:
        print("[!!] 没有 cookie, 先运行 login / wxlogin / cookie 命令")
        return None, None
    return cookie, mobile_session(cookie)


def plan_rows(data):
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        for k in ("rows", "data", "list", "result"):
            v = data.get(k)
            if isinstance(v, list):
                return v
            if isinstance(v, dict) and isinstance(v.get("rows"), list):
                return v["rows"]
    return []


def fmt_course(x, idx=None):
    prefix = "%3s " % idx if idx is not None else ""
    name = x.get("className") or x.get("lessonName") or x.get("planName") or "(无名)"
    room = x.get("classroomName") or ""
    teacher = x.get("classTeacherName") or ""
    applied = x.get("applyCount")
    cap = x.get("planStudentNum")
    flags = []
    if x.get("isApply"):
        flags.append("已报名")
    if x.get("isExpiry") or x.get("expiry"):
        flags.append("已截止")
    if x.get("planState"):
        flags.append(str(x["planState"]))
    return "%splanId=%s  %s  [%s/%s]  %s %s %s" % (
        prefix, x.get("planId"), name, applied, cap,
        room, teacher, ("(" + ",".join(flags) + ")") if flags else "")


def cmd_courses(args):
    _, s = need_cookie(args)
    if not s:
        return
    school_id, _ = parse_link(args.link)
    if not school_id:
        print("[!!] 无法从链接解析 schoolId: %s" % args.link)
        return
    print("schoolId=%s, 拉取课程列表...\n" % school_id)
    status, data = api_post(s, API_LIST,
                            {"schoolId": school_id, "rowStart": "0", "rowCount": "999"})
    if status != 200:
        print("[!!] HTTP %s: %s" % (status, err_text(data)))
        return
    rows = plan_rows(data)
    rows.sort(key=lambda x: -(int(x.get("planId") or 0)))
    for i, x in enumerate(rows, 1):
        print(fmt_course(x, i))
    print("\n共 %d 门课. 查详情: python gezhi_qiangke.py info --plan <planId>" % len(rows))
    print("抢课:  python gezhi_qiangke.py grab --plan <planId>")


def cmd_info(args):
    _, s = need_cookie(args)
    if not s:
        return
    school_id, link_plan = parse_link(args.link)
    plan_id = args.plan or link_plan
    if not (school_id and plan_id):
        print("[!!] 需要 schoolId 和 planId, 用 --link 或 --plan 指定")
        return
    status, data = api_post(s, API_INFO, {"schoolId": school_id, "planId": plan_id})
    if status != 200:
        print("[!!] HTTP %s: %s" % (status, err_text(data)))
        return
    if not isinstance(data, dict):
        print(data)
        return
    print("课程:   %s" % (data.get("className") or data.get("lessonName")))
    print("教室:   %s   教师ID: %s" % (data.get("classroomName"), data.get("classTeacherId")))
    print("容量:   %s 人, 已报 %s 人" % (data.get("planStudentNum"), data.get("applyCount")))
    print("状态:   planState=%s  isApply=%s  applyType=%s  isExpiry=%s"
          % (data.get("planState"), data.get("isApply"), data.get("applyType"), data.get("isExpiry")))
    print("时间:   开始=%s  截止=%s" % (ts(data.get("beginDate")), ts(data.get("expiryDate"))))
    print("限制:   性别=%s  年级=%s  面向班级=%s"
          % (data.get("planSex"), data.get("gradeNames"), data.get("classNames")))
    desc = (data.get("planDesc") or "").strip()
    if desc:
        print("简介:   %s" % desc.replace("\n", " ")[:200])


def ts(ms):
    if not ms:
        return "-"
    try:
        return datetime.fromtimestamp(int(ms) / 1000).strftime("%Y-%m-%d %H:%M")
    except Exception:
        return str(ms)


# ---------------------------------------------------------------- grab (手机 UA)

class Grabber:
    def __init__(self, args, school_id, plan_id):
        self.args = args
        self.school_id = school_id
        self.plan_id = plan_id
        self.session = mobile_session(load_cookie(args.cookie_file))
        self.stop = threading.Event()
        self.lock = threading.Lock()
        self.counter = count(1)
        self.last_verdict = None

    def log(self, msg, n=0, force=False):
        with self.lock:
            if force or n <= 5 or (n and n % 50 == 0):
                print("[%s] #%s %s" % (now(), n, msg))

    def describe(self):
        """回显真正发出的那个 POST (用 PreparedRequest, 和实际发包完全一致)"""
        body = {"schoolId": self.school_id, "planId": self.plan_id}
        p = self.session.prepare_request(
            requests.Request("POST", BASE + API_APPLY, files=form_data(body)))
        cookie = p.headers.get("Cookie", "")
        short = cookie if len(cookie) <= 70 else cookie[:67] + "..."
        curl_fields = " ".join("-F '%s=%s'" % (k, v) for k, v in body.items())
        raw = (p.body or "")
        if isinstance(raw, bytes):
            raw = raw.decode("utf-8", "replace")
        lines = ["实际发出的请求:", "  %s %s" % (p.method, p.url)]
        for h in ("Accept", "Accept-Encoding", "Accept-Language", "Connection",
                  "Content-Type", "Content-Length", "Referer", "Origin",
                  "User-Agent"):
            if h in p.headers:
                lines.append("  %s: %s" % (h, p.headers[h]))
        lines += [
            "  Cookie: %s" % short,
            "  body (multipart): %s" % raw.replace("\r\n", "\\r\\n")[:400],
            "  curl 等价命令:",
            "  curl -X POST '%s' -H 'Cookie: %s' -H 'User-Agent: %s' %s"
            % (BASE + API_APPLY, cookie, p.headers.get("User-Agent", ""), curl_fields),
        ]
        return "\n".join(lines)

    def classify(self, status, data):
        text = str(data)
        if status == 200:
            return "OK", ""
        if isinstance(data, dict):
            code = str(data.get("errCode") or "")
            if code in ERRCODE_MAP:
                return ERRCODE_MAP[code], err_text(data)
        if status in (401, 403) or any(w in text for w in DEAD_WORDS):
            return "DEAD", err_text(data)
        if any(w in text for w in FULL_WORDS):
            return "FULL", err_text(data)
        if any(w in text for w in DONE_WORDS):
            return "DONE", err_text(data)
        if any(w in text for w in NOT_OPEN_WORDS):
            return "NOT_OPEN", err_text(data)
        if any(w in text for w in OVER_WORDS):
            return "OVER", err_text(data)
        if any(w in text for w in OK_WORDS):
            return "OK", err_text(data)
        return "RETRY", err_text(data)

    def one_attempt(self, n):
        if self.args.verbose:
            with self.lock:
                print(self.describe())
        try:
            status, data = api_post(self.session, API_APPLY,
                                    {"schoolId": self.school_id, "planId": self.plan_id})
        except requests.RequestException as e:
            self.log("网络错误: %s" % e, n)
            return

        verdict, msg = self.classify(status, data)
        body = as_text(data)
        changed = verdict != self.last_verdict
        if self.args.verbose or changed:
            show = {
                "OK": "报名成功", "DEAD": "cookie 失效", "DONE": "已在报名列表",
                "FULL": "名额已满", "NOT_OPEN": "报名尚未开始, 继续挂机刷",
                "OVER": "报名已截止", "RETRY": "未识别的响应",
            }.get(verdict, verdict)
            with self.lock:
                if changed and not self.args.verbose:
                    print("[%s] #%s 状态变化 -> %s\n          响应原文: %s"
                          % (now(), n, show, body))
                else:
                    print("[%s] #%s 响应 HTTP %s 原文: %s" % (now(), n, status, body))
        if changed:
            self.last_verdict = verdict

        if verdict == "OK":
            self.log("★★★★★ 报名成功! 停止刷课", n, force=True)
            self.stop.set()
        elif verdict == "DEAD":
            self.log("cookie 失效/被踢下线, 停止. %s" % msg, n, force=True)
            self.stop.set()
        elif verdict == "DONE":
            self.log("已经在报名列表里了, 停止. %s" % msg, n, force=True)
            self.stop.set()
        elif verdict == "OVER":
            self.log("报名已截止/过期, 停止. %s" % msg, n, force=True)
            self.stop.set()
        elif verdict == "FULL":
            self.log("名额已满 %s" % ("(停止)" if self.args.stop_on_full else "(继续等退课)"), n)
            if self.args.stop_on_full:
                self.stop.set()
        elif verdict == "NOT_OPEN":
            self.log("报名还没开始, 继续刷...", n)
        else:
            self.log("HTTP %s 响应: %s" % (status, as_text(data, 200)), n)

    def worker(self):
        while not self.stop.is_set():
            n = next(self.counter)
            if self.args.max and n > self.args.max:
                self.stop.set()
                return
            self.one_attempt(n)
            if self.args.interval > 0:
                time.sleep(self.args.interval)

    def run(self):
        self.log("目标: schoolId=%s planId=%s -> %s"
                 % (self.school_id, self.plan_id, API_APPLY), force=True)
        self.log("线程 %d, 间隔 %.2fs, %s" % (
            self.args.threads, self.args.interval,
            "最多 %d 次" % self.args.max if self.args.max else "无限刷, Ctrl+C 停止"), force=True)
        if self.args.verbose:
            print("(每次请求都回显请求头 + 响应原文)")
        else:
            print(self.describe())
            print("(加 --verbose 可每次请求都回显请求头 + 响应原文)")

        threads = []
        for _ in range(max(1, self.args.threads)):
            t = threading.Thread(target=self.worker, daemon=True)
            t.start()
            threads.append(t)
        try:
            while any(t.is_alive() for t in threads):
                time.sleep(0.2)
        except KeyboardInterrupt:
            self.log("手动停止 (Ctrl+C)", force=True)
            self.stop.set()


def cmd_grab(args):
    _, s = need_cookie(args)
    if not s:
        return
    school_id, link_plan = parse_link(args.link)
    plan_id = args.plan or link_plan
    if not (school_id and plan_id):
        print("[!!] 需要 schoolId 和 planId, 用 --link 或 --plan 指定")
        return

    status, data = api_post(s, API_INFO, {"schoolId": school_id, "planId": plan_id})
    if status == 200 and isinstance(data, dict):
        print("课程: %s  [%s/%s]  isApply=%s"
              % (data.get("className") or data.get("lessonName"),
                 data.get("applyCount"), data.get("planStudentNum"), data.get("isApply")))
    else:
        print("课程信息获取失败 HTTP %s: %s (继续尝试报名)" % (status, err_text(data)))

    Grabber(args, school_id, plan_id).run()


# ---------------------------------------------------------------- main

def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except Exception:
        pass

    ap = argparse.ArgumentParser(description="gezhi-qiangke 抢课脚本")
    ap.add_argument("--link", default=DEFAULT_LINK, help="课程页链接 (自动提取 schoolId/planId)")
    sub = ap.add_subparsers(dest="cmd")

    sub.add_parser("login", help="PC 账密+验证码登录, 保存 cookie")
    sub.add_parser("wxlogin", help="PC 微信扫码登录, 保存 cookie")
    p_cookie = sub.add_parser("cookie", help="手动粘贴抓包 cookie")
    p_cookie.add_argument("--cookie-file", default=COOKIE_FILE)
    p_courses = sub.add_parser("courses", help="课程搜集: 列出所有可选课程")
    p_courses.add_argument("--cookie-file", default=COOKIE_FILE)
    p_info = sub.add_parser("info", help="课程详情")
    p_info.add_argument("--plan", default="", help="planId (课程链接里的那个数字)")
    p_info.add_argument("--cookie-file", default=COOKIE_FILE)
    p_grab = sub.add_parser("grab", help="无限刷报名")
    p_grab.add_argument("--plan", default="", help="planId (课程链接里的那个数字)")
    p_grab.add_argument("--interval", type=float, default=0.1)
    p_grab.add_argument("--threads", type=int, default=3)
    p_grab.add_argument("--max", type=int, default=0)
    p_grab.add_argument("--stop-on-full", action="store_true")
    p_grab.add_argument("--verbose", action="store_true",
                        help="每次请求都回显请求体和响应")
    p_grab.add_argument("--cookie-file", default=COOKIE_FILE)

    args = ap.parse_args()
    if not hasattr(args, "cookie_file"):
        args.cookie_file = COOKIE_FILE

    cleanup_images()

    if args.cmd == "login":
        cmd_login(args)
    elif args.cmd == "wxlogin":
        cmd_wxlogin(args)
    elif args.cmd == "cookie":
        cmd_cookie(args)
    elif args.cmd == "courses":
        cmd_courses(args)
    elif args.cmd == "info":
        cmd_info(args)
    elif args.cmd == "grab":
        cmd_grab(args)
    else:
        print(__doc__)


if __name__ == "__main__":
    main()
