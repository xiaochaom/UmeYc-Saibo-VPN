# UmeYc-Saibo-VPN

SteamOS Decky 插件形式的赛博加速器适配项目。

当前版本提供验证码和密码登录入口，并尝试调用赛博客户端安装包中发现的账号 API。首次登录前需要 Deck 能访问赛博服务。登录成功后 token 以仅当前用户可读的权限保存在 Decky 插件设置目录。

## 当前状态

- 已实现 Decky 插件界面、验证码/密码登录、会员时长暂停/恢复和加速启停入口。
- API 域名、路径和字段名来自用户提供的赛博 Windows 安装包。
- API 请求签名规则、字段枚举和服务端响应码尚未在 SteamOS 上验证；登录失败时请保留错误提示。
- 会员时长暂停/恢复对应客户端的 `/papi/product/trigger` 操作，需在真实账号上验证。
- 加速入口不会在没有真实 Linux 隧道时伪报成功。节点列表和 SteamOS 隧道尚未接入；安装包中的 Windows OpenVPN/TAP 与 Windows sing-tun 组件不能直接用于 SteamOS，待登录后确认线路响应再接入 Linux TUN。

## 构建

需要 Node.js、pnpm、Python 3。

```sh
pnpm install
pnpm check
pnpm test
pnpm package
```

安装包会生成在 `out/UmeYc-Saibo-VPN.zip`，在 Decky 设置中启用开发者模式后可从 ZIP 安装。
