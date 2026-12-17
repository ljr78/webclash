# WebClash

跑在 Debian 上的机场订阅代理管理器：**左边导航，右边内容**，在网页里管订阅、看节点、看连接与规则、点一下切换，全服务器就走这个代理。当前版本 **1.3.39**。

- 代理端口：`7890`（HTTP / SOCKS5 混合，局域网其它设备可直接当网关代理）
- Web 管理端口：`36688`
- 内核：mihomo（Clash.Meta），随包 v1.19.14，可在面板里一键检测并升级到最新版
- 面板纯 Python 标准库，零第三方依赖；系统要求 Debian 11+ / Ubuntu 20.04+

## 一、界面

左侧固定导航（共 8 项），底部常驻实时速率与内核内存；右侧是具体内容：

| 导航 | 内容 |
| --- | --- |
| **首页** | 当前节点、上下行速率、活跃连接、内核内存；3 分钟实时流量曲线；端口 / 机场 / 节点 / 内核版本 / 运行时长；规则·全局模式切换；重启内核 |
| **代理** | 全部机场合并后的节点列表，按机场筛选、搜索、全部测速，点一行即切换 |
| **订阅** | 机场（订阅）列表：新增 / 更新 / 编辑 / 停用 / 删除，显示节点数与上次更新时间 |
| **连接** | 内核当前活动连接（主机、网络、命中规则、链路、上下行、开始时间），可单条断开或全部关闭，每 2 秒刷新 |
| **规则** | 当前生效的分流规则表（序号 / 类型 / 内容 / 出口），可搜索，可切模式 |
| **日志** | 内核与面板最近输出，可选 150 / 400 / 1000 行 |
| **测试** | 出口 IP 对比（经代理 vs 直连）+ 12 个常用站点连通性卡片（可单独刷新、可「↗」直达网站）；节点测速在「代理」页 |
| **设置** | 代理端口、Web 端口、订阅自动更新间隔、管理员密码、关于 |

侧边栏底部：内核运行状态灯、**上传速率 / 下载速率 / 内核内存**、代理与 Web 端口、退出登录。

## 二、它做什么

1. 在「机场」里填订阅地址 → 后台拉取并解析（支持 **Clash YAML**，也支持 **Base64 / 明文分享链接**：ss、ssr、vmess、vless（含 REALITY）、trojan、hysteria2、tuic）
2. **支持多个机场**：每个机场单独缓存节点，统一合并到同一个 `PROXY` 选择组；机场多于一个时节点名自动带「机场名 · 」前缀，避免重名
3. 网页里一键测速、点选切换，选择结果写进内核缓存，重启后保留
4. 三种转发模式：规则模式（国内直连、其余走代理）、全局模式（全部走代理）、直连模式（全部 DIRECT，不走代理，适合临时排查）
5. **分流规则可直接套用机场的**：设置页「分流规则来源」可切到「跟随机场」，把订阅自带的 rules（几百条按域名/IP 分流）接管过来，出口统一指向本面板的 `PROXY` 组；切回「内置」只剩国内直连 + 兜底
6. 订阅按小时自动更新；新节点配置先过 `mihomo -t` 校验，坏订阅不会覆盖掉正在用的节点
7. 解析兼容 Clash 的块式（`- name: xxx`）与流式（`- { name: xxx, ... }`）节点写法，并自动剔除「剩余流量 / 套餐到期 / 请升级客户端」这类提示性假节点
8. **只用密码登录**，不填用户名；已登录状态下改密码只需输入两遍新密码，不需要当前密码
9. 端口、密码都在网页里改
10. **测试页 = 出口 IP + 网站连通性**：出口 IP 在上，网站连通性在下；节点延迟只在「代理」页测，测试页不重复
11. **网站连通性卡片**：12 个站点经本机 7890 代理并发访问首页，显示 HTTP 状态与往返耗时；每张卡片右侧两个圆形图标按钮：蓝色「复测」单独检测、绿色「外链」在浏览器新标签直达该站点（检测中图标会转圈）（走你自己的网络，不经代理）；结果写回配置，重开页面还在
12. **直连/全局/规则三种模式**：首页与代理页均可在规则模式、全局模式、直连模式间切换（直连模式仅保留内网直连，其余全部 DIRECT 不走代理）
13. **首页机场信息卡（置于首页最上方）**：读取订阅响应头 `subscription-userinfo` / `profile-title`，显示机场名（取订阅响应头或自定义名称）、来源域名、更新时间、已用/总量与进度条、到期时间与剩余天数
14. **首页 7 项统计**：当前节点、上行/下行速率、上传/下载总量、活跃连接、内核内存占用（并显示面板自身占用）
15. **品牌图标与标签页图标**：左上角为矢量徽标（渐变底 + 轨道环 + 交锋闪电，代表 Web × Clash），浏览器标签页同步显示同款图标（内嵌 SVG data URI，无需额外静态资源）
16. **日志不被断开噪声刷屏**：浏览器关页、端口扫描、keep-alive 超时触发的 ConnectionResetError / BrokenPipeError 不再打整段 traceback，`panel.log` 只剩启动行和真异常
17. **登录行为**：登录成功固定回首页；密码错误清空并重新聚焦密码框；会话失效或退出登录也回到登录框 + 首页；登录态落盘，重启面板不用重新登录
18. **布局自适应**：右侧内容区随浏览器宽度伸缩，KPI 卡片自动 1~4 列，≤1100px 侧栏收窄，≤880px 侧栏变顶栏
19. **内核一键升级 + 国内加速通道**：设置页可检测 mihomo 最新版并直接替换（按当前 CPU 架构自动选 amd64 / arm64 包，旧内核留 `.dist` 备份）；下载通道可在「直连 GitHub / 自动选择最快可用 / 各国内加速站」之间选，面板会实测每个站能不能真的拉到内核包，选自动则下载前现测现挑

## 三、安装

```bash
sudo apt install ./webclash_1.3.39_amd64.deb
```

安装脚本自动：

- 解包内核与面板到 `/opt/webclash`
- 生成 `/etc/webclash/config.json`（缺省管理员密码 `888888`，升级时沿用已有密码不覆盖）
- 生成 `/etc/mihomo/config.yaml`
- 注册并启动 `mihomo.service`、`webclash.service`

安装尾部会打印：

```
 Web 管理 : http://192.168.1.10:36688
 登录密码 : 888888（无需用户名）
 代理端口 : 7890
```

浏览器打开 `http://<服务器IP>:36688`（只需输入密码，缺省 `888888`），登录后先到「设置」改掉缺省密码；左侧标题旁会显示当前版本号。

## 四、上手三步

1. 「机场」页 → 填订阅地址 → 添加并更新，看到 `解析到 N 个节点`
2. 「代理服务器」页 → 点一个节点（蓝色高亮＝当前生效），可先「全部测速」挑个快的
3. 服务器上验证：

```bash
curl -x http://127.0.0.1:7890 -s https://api.ipify.org; echo   # 应返回节点出口 IP
```

局域网其它机器：系统代理指向 `192.168.1.10:7890`；终端里 `export https_proxy=http://192.168.1.10:7890`

## 五、目录与服务

| 路径 | 说明 |
| --- | --- |
| `/opt/webclash/app.py` | 面板后端（HTTP API + 订阅解析） |
| `/opt/webclash/static/index.html` | 面板前端（单页） |
| `/opt/webclash/bin/mihomo` | 代理内核 |
| `/etc/webclash/config.json` | 面板配置（机场列表、端口、密码哈希、内核密钥） |
| `/etc/webclash/airports/<id>.json` | 各机场解析后的节点缓存 |
| `/etc/mihomo/config.yaml` | 内核配置（面板生成，勿手改） |
| `/etc/mihomo/providers/ap<id>.yaml` | 每个机场对应一份节点文件 |
| `/var/log/webclash/*.log` | 日志（面板「日志」页可看） |

```bash
systemctl status mihomo webclash
systemctl restart mihomo        # 只重启内核
systemctl restart webclash      # 只重启面板（改 Web 端口后必须）
journalctl -u webclash -n 50
```

## 六、接口（便于二次开发）

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/api/login` | `{password}` → 写 Cookie（`username` 已不校验） |
| GET | `/api/state` | 运行状态、端口、节点数、机场数、当前节点 |
| GET | `/api/stats` | 实时速率（上行/下行 B/s）、累计流量、活跃连接数、内核与面板内存、内核运行时长 |
| GET | `/api/connections` | 活动连接列表 + 累计上下行 |
| POST | `/api/connections/close` | `{id}` 断开单条连接 |
| POST | `/api/connections/closeall` | 断开全部连接 |
| GET | `/api/rules` | 当前生效规则列表 + 模式 |
| GET | `/api/nodes` | 合并后的节点列表（名称/类型/机场/延迟）+ 当前选中 |
| POST | `/api/select` | `{name}` 切换节点 |
| POST | `/api/test` | `{names?}` 批量测速 → `{name: ms 或 -1}` |
| POST | `POST /api/sitetest` | `{keys?:[...]}` 测网站连通性，空则全部 |
| `/api/iptest` | 出口 IP 对比（走代理 / 直连） |
| POST | `/api/mode` | `{mode:"rule"\|"global"}` |
| GET | `/api/airports` | 机场列表 |
| POST | `/api/airports/save` | `{id?, name, url}` 新增或修改并更新 |
| POST | `/api/airports/update` | `{id}` 刷新某机场 |
| POST | `/api/airports/toggle` | `{id, enabled}` 启用/停用 |
| POST | `/api/airports/delete` | `{id}` 删除 |
| POST | `/api/settings` | `{proxy_port, web_port, auto_update_hours, rule_source}`，`rule_source` 取 `builtin`\|`airport` |
| POST | `/api/password` | `{new, new2}`（`new2` 复输一遍；已登录即可改，无需旧密码；`old` 传了才校验） |
| POST | `/api/restart` | 重启内核 |
| GET | `/api/log?lines=200` | 最近日志 |

## 七、常见问题

**1. 节点名是「当前设备未授权 / 请先关闭代理连接」**
机场侧的设备绑定限制：令牌只认原设备或原出口 IP，服务器拉取时被判成新设备，就会下发占位节点。去机场后台解绑原设备，或改用支持多设备的令牌。

**2. 节点全部超时**
先确认同一订阅在手机上可用，再看服务器能否出网：`curl -I https://www.google.com -x http://127.0.0.1:7890`。

**3. 机场规则怎么用？**
「设置 → 分流规则来源」选「跟随机场」。面板会把该机场 `rules:` 里的规则逐条搬进内核配置，出口统一改写为 `PROXY`（`DIRECT`/`REJECT` 保持原样），需要额外规则文件的 `RULE-SET`、`SUB-RULE` 会被丢弃，最后由 `GEOIP,CN,DIRECT` + `MATCH,PROXY` 兜底。切换时会先备份配置、跑 `mihomo -t` 自检，校验失败自动回滚，不会把面板切死。

**4. 改完密码登录不上（旧版问题）**
1.3.1 及以前每次读配置都顺手写回文件，面板每秒轮询 `/api/stats`，会把刚改的密码用旧内容覆盖掉。1.3.2 起改为「只在真需要补字段时落盘」，并把读改写串行化，改密后还会回读校验，成功后立即生效。忘了密码可在服务器上重设为缺省值：
```bash
python3 - <<'PY'
import json
p="/etc/webclash/config.json"; c=json.load(open(p))
c["pass_salt"]="webclash"
c["pass_sha256"]="2fcc991fce8a61dea724b591308859a978a091df0d116af048da07e5f89a027e"
json.dump(c,open(p,"w"),ensure_ascii=False,indent=2)
PY
systemctl restart webclash      # 之后用 888888 登录
```

**5. 端口被占用**
`ss -lntp | grep -E '7890|36688'` 查占用；在「设置」里换端口即可（Web 端口改完要 `systemctl restart webclash`）。

**6. 卸载**
```bash
sudo apt remove webclash     # 保留配置
sudo apt purge webclash      # 配置和日志一起删
```

## 八、从源码重新打包

```bash
# 需要 Debian/Ubuntu + dpkg-deb，并放好对应架构的内核二进制
bash build-deb.sh              # 默认一次产出两个平台
# 产物：build/webclash_1.3.39_amd64.deb 和 build/webclash_1.3.39_arm64.deb

ARCH=amd64 bash build-deb.sh   # 只出 x86_64（用 build/mihomo）
ARCH=arm64 bash build-deb.sh   # 只出 ARM64（用 build/mihomo-arm64）
```

内核按架构分开存放：`build/mihomo`（amd64-compatible）、`build/mihomo-arm64`（mihomo-linux-arm64）。面板部分为纯 Python 标准库，与架构无关；两个包只在内核二进制和 `Architecture` 字段上不同。

```
webclash/
├── app.py                 # 后端：订阅解析 + 多机场合并 + 配置生成 + HTTP API
├── static/index.html      # 前端：左侧导航单页
├── systemd/               # mihomo.service / webclash.service
├── debian/                # dpkg 控制文件
└── build-deb.sh
```


## 九、内核升级用的国内加速通道

`app.py` 里 `GH_MIRRORS` 维护一份加速站清单，每一项是「id / 显示名 / 前缀」，用法为 `前缀 + 原始 GitHub URL`。当前内置：

| id | 站点 | 说明 |
| --- | --- | --- |
| `none` | — | 不使用加速，直连 GitHub |
| `auto` | — | 下载前并发探测，取延迟最低的可用通道（默认） |
| `ghproxy` | gh-proxy.com | |
| `ghproxyorg` | gh-proxy.org | |
| `catmak` | gh.catmak.name | |
| `ghproxynet` | ghproxy.net | |
| `moeyy` | github.moeyy.xyz | |
| `llkk` | gh.llkk.cc | |

这些站点生命周期很短（有的域名已彻底停站），所以面板不信任写死的结论：「测试各通道」和「自动」都是运行期真的发一个 `Range: bytes=0-2047` 请求，校验返回内容是不是 gzip（内核包是 .gz），再决定能不能用。要增删站点，改 `GH_MIRRORS` 一处即可，前端下拉与测速会自动跟着变。

指定通道下载失败时，面板会自动再测一遍并换最快的可用通道重试一次，错误信息里保留两次失败原因。

## 十、说明

- 安装包与源码**不含任何机场订阅**：装上就是 0 机场，订阅地址由使用者自己填写并保存在 `/etc/webclash/config.json`。
- 面板是纯 HTTP，密码明文传输。放到公网请自行加一层 HTTPS 反代（Nginx / Caddy）或只允许内网访问。
