# 开发交接与当前进度

更新时间：2026-12-11（Asia/Shanghai）

当前开发版本：`0.8.0`

目标平台：SteamOS / Steam Deck / Decky Loader

协议基线：赛博 Windows 客户端 `5.3.8`

## 项目约束

- 账号、会员、游戏和线路能力统一使用 Windows 5.3.8 协议，不再使用 macOS token 或扫码登录。
- 不把手机号、短信验证码、token、线路 IP、线路端口、线路用户名或线路密码写入日志、测试、文档或 Git。
- 设置文件权限必须保持 `0600`；完整手机号和验证码不得落盘。
- 只有 Linux 隧道真实建立并验证游戏流量进入线路后，界面才可以显示“已加速”。
- 隧道启动失败、停止加速、插件卸载或后端退出时，必须回滚路由、DNS 和子进程。
- 安装新包后必须立即重载 Decky 插件，并回读版本与后端健康状态，不能要求用户重启设备。
- Git 作者固定使用匿名身份：`xiaochaom <114514+xiaochaom@users.noreply.github.com>`。

## 已实现功能

### Windows 账号协议

- 手机号短信验证码登录：
  - 发码：`/papi/member/sendCode`
  - 登录：`/papi/member/login`
- 登录请求已经实机验证成功。
- 只保存 Windows token、客户端 UUID 和脱敏账号。
- 已移除 macOS 登录、macOS token、扫码登录和独立“线路授权”模块。
- `client_uuid` 使用 32 位小写十六进制格式。

### 会员状态

- 查询：`/papi/member/getServerTime`
- 暂停/恢复：`/papi/product/trigger`
  - 暂停：`action=stop`
  - 恢复：`action=open`
- 实机验证结果：
  - 会员状态读取成功。
  - 剩余时间曾回读为 `6,182,179` 秒，约 `1,717` 小时。
  - 暂停和恢复均实际调用成功，并在测试后恢复到原来的暂停状态。
- 界面按“总小时 + 分钟”展示剩余时长。

### 游戏与区服

- 热门游戏：`/papi/game/getNewGameList`
- 搜索游戏：`/papi/game/searchGameCategoryList`
- 区服列表：`/papi/game/gameListByCategory`
- Windows 游戏库、搜索和区服选择已在 Deck 实测可用。
- 最近一次读取到的选择为：
  - 游戏：星际战甲（`game_id=30`）
  - 区服：steam服2（`game_zone_id=3928`、`server_id=1`）
- 游戏选择会清除旧节点，避免跨区服复用线路。

### 节点界面与安全解析

- `0.7.7` 已新增节点列表和节点选择界面。
- 后端已实现：
  - `get_nodes`
  - `select_node`
- 查询顺序：
  1. `/papi/game/getNewGameAcceInfo`
  2. `/papi/server/getNewLines`
- 前端只接收公开字段：
  - `line_id`
  - `name`
  - `area_id`
  - `ping`
  - `is_default`
  - `protocol_type`
- 入口 IP、端口、用户名、密码和 `protocol_pass` 不返回前端，也不持久化。

### 标准 Shadowsocks SteamOS 隧道

- Decky 后端使用官方 `root` 插件标志运行，以获得创建 TUN 和策略路由所需权限。
- 隧道实现使用官方 sing-box `1.14.9` Linux amd64 构建。
- 官方压缩包 SHA-256：`24cadd90f6907ea0c5786a7dd61a3bfc1aa6b6fd0c4455fcf8737b57f6018f33`。
- 提取后二进制 SHA-256：`82b7f19e7e5b381d317d4396c1e5d7849ac123ba2719ca4feb9cf1a627befc0f`。
- 插件启动时会再次验证二进制哈希；不匹配时拒绝启动隧道。
- 当前支持的 SS 方法包括官方测试线路使用的 `aes-128-cfb`，以及常见 AEAD/SS2022 方法。
- 支持标准 SIP002 `ss://` 解析；当前测试版拒绝带 SIP003 插件参数的线路。
- TUN 接口名：`saibo0`。
- TUN 地址：`172.19.0.1/30`。
- sing-box 使用 `auto_route`、`strict_route` 和 `auto_detect_interface`，私有地址保持直连。
- 线路密码只保存在后端内存和启动前的 `0600` 临时配置中；TUN 创建成功后立即删除配置文件。
- 停止、失败或插件卸载时终止整个 sing-box 进程组，并删除配置和运行日志。

2026-12-11 实机联调结果：

- 插件版本 `0.8.0` 已通过 Decky 官方安装流程安装并重载。
- 后端实际 UID/GID 为 root，具备 TUN/路由能力。
- 固定 sing-box 二进制哈希回读一致。
- 官方提供的临时标准 Shadowsocks 线路使用 `aes-128-cfb`，sing-box 配置检查通过。
- 隧道启动成功，`saibo0` 存在，sing-box 进程为 1 个。
- 策略路由表 `2022` 和规则 `9000–9010` 正常创建。
- 经隧道的 HTTPS TCP 公网访问成功。
- 经隧道向公网 DNS 发送 UDP 查询并收到有效响应。
- 测试结束后已调用停止和清除：`saibo0` 消失、sing-box 进程为 0、策略规则和路由为 0、秘密文件为 0，原 WLAN 默认路由保持正常。
- 真实测试服务器、端口和密码不得写入仓库、文档、测试或日志。

## Windows 5.3.8 请求协议

### 签名

```text
md5(urlencode(sorted(fields)).lower() + SIGNING_KEY)
```

`SIGNING_KEY` 已在代码中按官方客户端实现使用，不要在新文档、日志或工单中重复暴露。

### 关键请求头

- `Version: 538`
- `Channel: 1`
- `Systype: 1`
- `Apihost: 1`
- `Clientapp: 0`
- `Clienttype: 0`
- `Clientuuid: <32 位小写十六进制>`
- `Userid`：当前线路请求仍使用 `0`，这是待确认项。

### 登录参数

发码：

```text
areacode=86
objects=<手机号>
type=11
```

登录：

```text
areacode=86
channel=官方绿色包
code=<验证码>
objects=<手机号>
password=0
type=11
```

空的 `unionid` 和 `wx_openid` 不发送、不参与签名。

## 节点接口当前状态

### 已确认

`/papi/game/getNewGameAcceInfo` 已成功返回真实游戏配置。曾对“绝地求生 / kakao 韩服”确认：

- `local_run_type=TCP_AND_UDP`
- `modes=1,4,5,6`

`/papi/server/getNewLines` 的签名错误已经解决。正确字段集合目前为：

```text
game_zone_id
is_lowconf=0
is_packetcapture=0
is_vmachine=0
mode=1（若游戏支持 1；否则取 modes 中首个模式）
ping_info=0（目前仍是占位值）
server_id
token
```

### 当前服务器响应

节点请求当前持续返回业务错误：

```text
code=100122
您手速太快了，请重新加速一次吧！
```

换游戏和区服后仍相同，因此不是单个游戏的问题。不要高频重试，以免扩大服务端限流。

### 待确认的可能原因

1. 官方客户端在线路请求前执行真实线路测速，并生成非占位的 `ping_info`。
2. 官方客户端登录后请求头可能使用真实 `Userid`，插件当前仍为 `0`。
3. Windows 启动线路还使用真实 `account`；插件为隐私安全只保存脱敏手机号，尚未取得官方定义的账号标识。
4. 可能缺少 `checkNewLine` 或其他前置调用。

会员接口 `/papi/member/getServerTime` 的响应中没有可用的用户 ID，不能从该接口补齐 `Userid`。

## 后续线路与启动接口线索

### 线路接口

- `/papi/server/getNewLines`
- `/papi/server/checkNewLine`

`checkNewLine` 已确认可能返回下列敏感字段，处理时禁止输出：

- `line_id`
- `port`
- `entrance_ip`
- `username`
- `password`
- `entrance_id`
- `export_id`
- `protocol_type`
- `protocol_pass`

### 启动接口

`/papi/server/start` 的 Windows 参数线索包括：

- `account`
- `entrance_id`
- `export_id`
- `game_zone_id`
- `line_id`
- `mode`
- `mode_type`
- `port`
- `shunt_line_id`（部分分支）
- `shunt_line_port`（部分分支）
- `token`

启动后可能还必须调用：

- `/papi/server/syncStart`
- `/papi/member/pingLink`

停止或上报结束可能使用：

- `/papi/server/endUp`

在调用 `/papi/server/start` 前，必须先明确字段语义和停止/回滚流程，不能用真实账号盲目试错。

## 加速底层分析

Windows 安装包中存在多套底层：

- `proxy*.sys`、`process*.sys`、`fnfilter.sys`：Windows 内核过滤/转发。
- `tun.exe`：TUN 组件。
- `nfapi.dll`、`nfsrvapi.dll`、`proxysdk.dll`：官方私有转发组件。
- `mode3/openvpn.exe`：OpenVPN 模式。

SteamOS 不能复用 Windows `.sys` 驱动。官方已提供标准 Shadowsocks 临时线路，以下方案已经实机验证：

```text
游戏 TCP/UDP
  → SteamOS TUN
  → sing-box 或 shadowsocks-rust
  → 赛博 SS 节点
```

仍需官方明确账号线路自动接入所需信息：

- 是否兼容 SIP002 `ss://`。
- 加密方法准确名称。
- 是否支持 UDP Relay。
- 是否使用 `simple-obfs`、`v2ray-plugin` 等插件。
- `protocol_type`、`protocol_pass` 的语义与解码方式。
- `Userid`、`ping_info` 的生成规则。
- `checkNewLine`、`server/start`、心跳和停止接口完整字段。
- 是否允许 Linux 客户端使用 sing-box 或 shadowsocks-rust。

## 隧道实现安全要求

真实隧道实现必须满足：

1. 启动前保存原路由、DNS 和相关网络状态。
2. 线路凭据只保存在后端内存或权限受限的短生命周期文件中。
3. 不把秘密传给 Decky 前端。
4. 启动隧道后验证进程、TUN 接口、目标路由和 TCP/UDP 流量。
5. 验证全部成功后才设置 `accelerating=true`。
6. 任一步失败都终止子进程并完整回滚网络。
7. 停止、插件卸载、Decky 后端退出时执行同一回滚逻辑。

当前 `set_acceleration` 只有在 sing-box 进程存活且 `saibo0` 成功创建后才返回成功；没有完整线路时仍会失败，不会伪报成功。

## 构建、测试与安装

本地仓库：

```text
/Volumes/T7/tools/UmeYc-Saibo-VPN
```

构建验证：

```sh
pnpm check
pnpm build
python3 -m unittest discover -s tests -v
pnpm package
```

当前验证结果：

- TypeScript 检查通过。
- Rollup 前端构建通过。
- Python 后端 `32` 项测试通过。
- `0.8.0` 安装包已在 Deck 安装。
- 安装后回读版本为 `0.8.0`，后端健康，登录状态保留。
- root 权限、sing-box 固定哈希、TUN、TCP、UDP 和停止回滚均已实机验证。

当前安装包：

```text
out/UmeYc-Saibo-VPN.zip
SHA-256: dce2c811b64729a88d50e9574a4e3dd4a89bd42cc7c032ba4459f1d3571dcc1c
```

Deck 连接通常使用 SSH 别名 `deck`。IP 可能变化，不要在代码中固化。

安装必须走 Decky 官方 RPC，不能直接覆盖插件目录。固定流程：

1. 上传 ZIP 到 Deck 临时目录。
2. 调用 Decky `utilities/install_plugin` 并确认安装。
3. 等待 `loader/plugin_download_finish`。
4. 完整重载插件前后端。
5. 重新连接 Decky WebSocket（重载时旧连接可能正常关闭）。
6. 回读 `loader/get_plugins`，确认版本。
7. 调用插件 `get_account`，只检查脱敏健康状态。

## 下一位开发者建议执行顺序

1. 根据官方说明修正 `Userid`、`ping_info` 和线路调用顺序，不要继续高频探测 `getNewLines`。
2. 用单次脱敏请求验证 `getNewLines`，只输出错误码、字段名和公开节点字段。
3. 实现 `checkNewLine`，把标准 SS 的服务器、端口、方法和密码只交给后端内存线路对象。
4. 对接 `/papi/server/start`、`syncStart`、`pingLink` 和 `endUp`，保持失败时的本地回滚和服务端状态回滚一致。
5. 把官方节点选择与已验证的 `SingBoxTunnel` 连接起来，不要把线路秘密返回前端。
6. 补充 sing-box 异常退出、Decky 强制重载、系统休眠/唤醒和网络切换测试。
7. 根据游戏的目标 IP/域名决定全局 TUN 或按游戏路由；当前已验证的是全局 TUN。
8. 正式线路接入后再移除仅供调试的 `configure_test_ss` RPC。

## Git 状态

- 远端：`git@github.com:xiaochaom/UmeYc-Saibo-VPN.git`
- 默认分支：`main`
- `0.7.7` 已提交并推送，commit 为 `dfc120bd4da13ab259bb15512acfab41f6342004`。
- `0.8.0` Shadowsocks/TUN 代码纳入本次提交；以仓库最新 commit 为准。
- 不要提交 `out/`、临时探测脚本、抓包、token、线路配置或本机缓存。
