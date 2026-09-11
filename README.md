# gezhi-qiangke

智慧校园云平台（edu.gezhi.fj.cn，校和家）选课抢课脚本。

课程链接格式：

```
http://edu2.gezhi.fj.cn/index.html?a=0#/education/{schoolId}/elective/class_info/{planId}/{type}
```

例：`.../#/education/1812/elective/class_info/3212/apply` → `schoolId=1812`、`planId=3212`

## 特性

- **三种登录方式**
  - `login` — PC 账号 + 密码 + 图形验证码（验证码图片自动弹出）
  - `wxlogin` — PC 微信扫码登录（二维码自动弹出，微信扫一下即可）
  - `cookie` — 手动粘贴抓包 cookie（Fiddler/Charles 从微信里抓）
- **双 UA**：登录用 PC UA，抢课请求用手机 UA（内置 MicroMessenger UA，模拟微信内 XHR）
- **课程搜集** — 列出全部可选课程：planId、已报/容量、是否已报、是否截止
- **课程详情** — 容量、报名起止时间、面向班级、简介
- **无限刷报名** — 多线程循环 POST，自动识别响应状态：
  - 报名成功 → 停止
  - 名额已满 → 默认继续刷（等别人退课），`--stop-on-full` 可改为停止
  - 报名未开始 → **继续刷**（提前挂机，到点自动抢）
  - 已报名 → 停止；已截止 → 停止；cookie 失效 → 停止
  - 状态每次变化都会打印（例如 `未开始 → 满员 → 成功`）
- 启动时自动清理上次的验证码/二维码图片

## 安装

```bash
pip install requests
```

## 使用

### 1. 登录拿 cookie（三选一）

```bash
# 方式一: 账密登录, 自动弹验证码图片
python gezhi_qiangke.py login

# 方式二: 微信扫码, 自动弹二维码, 用微信扫 + 手机确认
python gezhi_qiangke.py wxlogin

# 方式三: 手动抓包 (Fiddler/Charles), 复制完整 Cookie 请求头粘贴
python gezhi_qiangke.py cookie
```

成功后 cookie 保存在 `cookie.txt`。

> 登录只能走微信 OAuth 或账密验证码，脚本无法自己完成认证，所以必须扫码/输验证码一次。

### 2. 找课

```bash
python gezhi_qiangke.py courses            # 列出所有可选课程
python gezhi_qiangke.py info --plan 3212   # 看某门课的详情(容量/报名时间/面向班级)
```

### 3. 抢课

```bash
python gezhi_qiangke.py grab --plan 3212

# 常用参数
python gezhi_qiangke.py grab --plan 3212 \
    --threads 3          # 并发线程数 (默认 3)
    --interval 0.1       # 每次请求间隔秒, 0 = 不停刷 (默认 0.1)
    --max 0              # 最大尝试次数, 0 = 无限 (默认 0)
    --stop-on-full       # 名额满时停止 (默认继续刷等退课)
    --verbose            # 每次请求都回显请求体和响应
    --cookie-file f.txt  # 多账号同时刷时指定不同 cookie 文件
```

`grab` 启动时会把实际发出的请求完整打印出来（URL、请求头、multipart 请求体，外加一条等价 curl 命令），方便确认发对了：

```
实际发出的请求:
  POST http://edu.gezhi.fj.cn/school/elective/plan/apply/add.json
  Content-Type: multipart/form-data; boundary=cbb6d426d130f91dc9fd1396743746b6
  Accept:       application/json, text/plain, */*
  User-Agent:   Mozilla/5.0 (Linux; Android 16; PLQ110 ... MicroMessenger/8.0.70.3060 ...)
  Referer:      http://edu.gezhi.fj.cn/index.html?a=0
  Cookie:       JSESSIONID=...-un1
  body (multipart): --cbb6...\r\nContent-Disposition: form-data; name="schoolId"\r\n\r\n1812\r\n...
  curl 等价命令:
  curl -X POST '...' -H 'Cookie: ...' -H 'User-Agent: ...' -F 'schoolId=1812' -F 'planId=3212'
```

服务器返回的内容也会打出来——**状态变化时**打印响应原文，加 `--verbose` 则每次请求都打：

```
[22:58:54] #1 状态变化 -> 报名尚未开始, 继续挂机刷
          响应原文: {"errCode": "23011204", "message": "当前选修班未开始开放报名，请按时报名", "rs": 0, "toUser": true}
[22:58:54] #1 报名还没开始, 继续刷...
```

抢到名额那一刻会直接打出成功响应原文，然后停止：

```
[09:00:01] #7 状态变化 -> 报名成功
          响应原文: {"rs": 1, ...}
[09:00:01] #7 ★★★★★ 报名成功! 停止刷课
```

课不在默认链接里时，用 `--link` 指定完整课程链接（自动提取 schoolId/planId）：

```bash
python gezhi_qiangke.py courses --link "http://edu2.gezhi.fj.cn/index.html?a=0#/education/1812/elective/class_info/9999/apply"
```

**抢课建议**：报名时间没到就可以先把脚本挂上，它会把 `报名未开始` 当正常状态一直刷，到点自动抢；此时建议 `--interval 1` 省资源，开抢前再换 `--interval 0`。

## 原理

| 环节 | 说明 |
|---|---|
| PC 密码登录 | `GET /code/show.json` 图形验证码（绑定 JSESSIONID）→ `POST /login/console/login.json`，字段 `userAccount` / `password` / `code` |
| PC 微信扫码 | 复刻登录页 `WxLogin` 组件：`open.weixin.qq.com/connect/qrconnect` 拿 uuid → 下载二维码 → 长轮询 `lp.open.weixin.qq.com` 等 `wx_code` → 用 code 请求 `/login/console/doauth.html` 换登录态 |
| 微信内登录 | OAuth2 `snsapi_userinfo`，无法脚本化，只能抓包导入 cookie |
| 抢课 | POST 报名接口，FormData + 手机 UA + cookie，按响应状态分类处理 |

接口（从站点前端 bundle 里挖出来的真实路径，前端路由是 `/education/:schoolId/elective/class_info/:planId/:type`）：

| 用途 | 接口 | 参数 |
|---|---|---|
| 课程列表 | `POST /school/elective/plan/apply/list.json` | `schoolId, rowStart, rowCount` |
| 课程详情 | `POST /school/elective/plan/info.json` | `schoolId, planId` |
| **报名** | `POST /school/elective/plan/apply/add.json` | `schoolId, planId`（可选 `studentId, applyDesc`） |
| 撤销报名 | `POST /school/elective/plan/apply/cancel.json` | `schoolId, planId` |
| 已选课程 | `POST /school/elective/plan/student/list.json` | `schoolId, ...` |

前端用 axios 提交 `FormData`，所以脚本也发 **multipart/form-data**（用 urlencoded 会被后端走到 HTML 错误视图，拿不到结构化错误）。HTTP 2xx = 成功，非 2xx = 失败，错误体是：

```json
{"errCode":"23011204","message":"当前选修班未开始开放报名，请按时报名","rs":0,"toUser":true}
```

脚本优先按 `errCode` 判定状态（比匹配文案可靠），未收录的码退回关键词匹配：

```
状态变化 -> 报名尚未开始, 继续挂机刷: 错误码 23011204: 当前选修班未开始开放报名，请按时报名
```

## 文件说明

| 文件 | 说明 |
|---|---|
| `gezhi_qiangke.py` | 主脚本 |
| `cookie.txt` | 登录后自动生成，抢课时读取 |
| `captcha.jpg` / `wx_qr.jpg` | 登录过程的临时图片，启动时自动清理 |

## 注意

- cookie 会过期：`grab` 检测到掉线会停下并提示重新登录
- 请求频率别开太猛（建议 `--threads 3 --interval 0.1` 起步），避免给学校服务器造成压力或触发封禁
- 仅用于个人选课辅助
