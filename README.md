# WebClash 1.3.39

自托管的机场订阅代理管理器：在网页里填入机场订阅地址，解析出节点并生成 mihomo 配置，由本机 mihomo 内核对外提供混合代理端口。单文件 Python 后端 + 单页前端，无第三方 Python 依赖。

## 运行环境

- Debian 11/12、Ubuntu 22.04+、Armbian（amd64 / arm64）
- Python 3.9+（仅标准库）
- systemd（用于托管 `webclash.service` 与 `mihomo.service`）
- ca-certificates（拉取订阅用）

## 目录结构

```
app.py                     # 后端（HTTP 服务、订阅解析、内核控制）
static/index.html          # 单页前端
packaging/systemd/         # systemd 单元
packaging/logrotate/       # 日志轮转
packaging/debian/          # deb 安装包维护脚本
VERSION                    # 版本号
```

## 端口

| 用途 | 端口 |
| --- | --- |
| Web 管理 | 36688 |
| 混合代理（HTTP/SOCKS5） | 7890 |

## 安装

1. 安装 deb 包（amd64 / arm64 按机器架构选择）。
2. 首次安装会在 `/etc/webclash/config.json` 生成随机密钥，并初始化 mihomo 配置于 `/etc/mihomo/`。
3. 访问 `http://<服务器IP>:36688`，用密码登录（仅密码，无用户名）。
4. 在「机场」页填入自己的订阅地址；订阅内容与密钥只保存在本机 `/etc/webclash/`，不会上传到任何服务器。

## 运行期文件（不随仓库分发）

- `/etc/webclash/config.json` —— 面板配置与密钥
- `/etc/webclash/airports/` —— 各机场订阅与解析结果
- `/etc/mihomo/` —— 由面板生成的内核配置
- `/var/log/webclash/` —— 面板日志

## 说明

- 仓库内不含任何机场、订阅地址或节点数据，也不含 mihomo 内核二进制；内核由安装包提供，并可在面板内按架构在线升级。
- 本版为 Python 单文件实现。后续大版本若改用其他实现语言，属于不兼容的全新基线，不与本版共用配置。
