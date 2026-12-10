import { callable, definePlugin } from "@decky/api";
import { ButtonItem, PanelSection, TextField } from "@decky/ui";
import { useEffect, useState } from "react";
import { FaShieldAlt } from "react-icons/fa";

type Account = {
  logged_in: boolean;
  account?: string;
  time_paused?: boolean;
  membership_status?: "unknown" | "available" | "error";
  remaining_seconds?: number;
  membership_end_time?: string;
  accelerating?: boolean;
  selected_game?: { game_id: string; name: string };
  selected_zone?: { game_zone_id: string; server_id?: string; name: string };
  selected_node?: { line_id: string; name: string };
};
type Result = { ok: boolean; message: string; account?: Account };
type Game = {
  game_id: string;
  game_zone_id: string;
  server_id: string;
  name: string;
  server_name: string;
};
type GameCatalog = { ok: boolean; message: string; games: Game[] };
type CodeRequestState = "idle" | "sending" | "sent" | "error";

const getAccount = callable<[], Account>("get_account");
const sendLoginCode = callable<[string, string], Result>("send_login_code");
const loginWithCode = callable<[string, string, string], Result>("login_with_code");
const logout = callable<[], Result>("logout");
const refreshAccount = callable<[], Result>("refresh_account");
const setTimePaused = callable<[boolean], Result>("set_time_paused");
const setAcceleration = callable<[boolean], Result>("set_acceleration");
const getGameCatalog = callable<[string], GameCatalog>("get_game_catalog");
const selectGame = callable<[Game], Result>("select_game");
const clearGameSelection = callable<[], Result>("clear_game_selection");

function formatDuration(seconds?: number) {
  if (seconds === undefined || !Number.isFinite(seconds) || seconds < 0) return "未读取";
  const days = Math.floor(seconds / 86400);
  const hours = Math.floor((seconds % 86400) / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  if (days > 0) return `${days} 天 ${hours} 小时`;
  if (hours > 0) return `${hours} 小时 ${minutes} 分钟`;
  return `${minutes} 分钟`;
}

function SaiboPanel() {
  const [account, setAccount] = useState<Account>({ logged_in: false });
  const [phone, setPhone] = useState("");
  const [areaCode, setAreaCode] = useState("86");
  const [code, setCode] = useState("");
  const [codeCountdown, setCodeCountdown] = useState(0);
  const [codeRequestState, setCodeRequestState] = useState<CodeRequestState>("idle");
  const [codeMessage, setCodeMessage] = useState("");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [games, setGames] = useState<Game[]>([]);
  const [catalogLoaded, setCatalogLoaded] = useState(false);

  useEffect(() => {
    void getAccount().then(setAccount).catch(() => setMessage("读取账号状态失败。"));
  }, []);

  useEffect(() => {
    if (codeCountdown <= 0) return;
    const timer = window.setInterval(() => {
      setCodeCountdown((remaining) => Math.max(0, remaining - 1));
    }, 1000);
    return () => window.clearInterval(timer);
  }, [codeCountdown]);

  async function run(action: () => Promise<Result>) {
    setBusy(true);
    setMessage("");
    try {
      const result = await action();
      setMessage(result.message);
      if (result.account) setAccount(result.account);
      return result.ok;
    } catch (error) {
      setMessage(error instanceof Error ? error.message : "请求失败，请检查网络后重试。");
      return false;
    } finally {
      setBusy(false);
    }
  }

  async function requestCode() {
    const normalizedPhone = phone.replace(/\s+/g, "");
    const normalizedAreaCode = areaCode.replace(/^\+/, "").trim();
    setBusy(true);
    setMessage("");
    setCodeRequestState("sending");
    setCodeMessage("请求已触发，正在联系赛博短信服务…");
    try {
      const result = await sendLoginCode(normalizedPhone, normalizedAreaCode);
      setCodeMessage(result.message);
      if (result.ok) {
        setCodeRequestState("sent");
        setCodeCountdown(60);
      } else {
        setCodeRequestState("error");
      }
    } catch (error) {
      setCodeRequestState("error");
      setCodeMessage(error instanceof Error ? error.message : "短信请求失败，请稍后重试。");
    } finally {
      setBusy(false);
    }
  }

  async function submitLogin() {
    const normalizedPhone = phone.replace(/\s+/g, "");
    const normalizedAreaCode = areaCode.replace(/^\+/, "").trim();
    const ok = await run(() => loginWithCode(normalizedPhone, code.trim(), normalizedAreaCode));
    if (ok) setCode("");
  }

  async function loadGames() {
    setBusy(true);
    setMessage("");
    try {
      const result = await getGameCatalog("");
      setGames(result.games || []);
      setCatalogLoaded(true);
      setMessage(result.message);
    } catch {
      setCatalogLoaded(true);
      setMessage("游戏目录读取失败，请检查网络后重试。");
    } finally {
      setBusy(false);
    }
  }

  if (account.logged_in) {
    return (
      <>
        <PanelSection title="赛博加速器">
          <div>已登录：{account.account || "赛博账号"}</div>
          <div>加速状态：{account.accelerating ? "已启用" : "未启用"}</div>
          <div>当前游戏：{account.selected_game?.name || "未选择"}</div>
          <div>当前区服：{account.selected_zone?.name || "未选择"}</div>
          <div>当前节点：{account.selected_node?.name || "未选择"}</div>
          <ButtonItem
            layout="below"
            disabled={busy || (!account.accelerating && !account.selected_node)}
            onClick={() => void run(() => setAcceleration(!account.accelerating))}
          >
            {account.accelerating ? "停止加速" : "启用加速"}
          </ButtonItem>
          {!account.selected_node && (
            <div style={{ opacity: 0.8, fontSize: "12px" }}>
              启用前必须选择游戏、区服和真实线路节点；目前不会修改 SteamOS 路由。
            </div>
          )}
        </PanelSection>
        <PanelSection title="游戏与区服">
          <ButtonItem layout="below" disabled={busy} onClick={() => void loadGames()}>
            {catalogLoaded ? "刷新游戏目录" : "读取游戏目录"}
          </ButtonItem>
          {games.slice(0, 30).map((game) => (
            <ButtonItem
              key={`${game.game_id}:${game.game_zone_id}:${game.server_id}`}
              layout="below"
              disabled={busy}
              onClick={() => void run(() => selectGame(game))}
            >
              {game.name}{game.server_name ? ` · ${game.server_name}` : ""}
            </ButtonItem>
          ))}
          {catalogLoaded && games.length === 0 && (
            <div>官方接口当前没有返回可选游戏，无法继续选择区服和节点。</div>
          )}
          {(account.selected_game || account.selected_zone || account.selected_node) && (
            <ButtonItem layout="below" disabled={busy || account.accelerating} onClick={() => void run(clearGameSelection)}>
              清除选择
            </ButtonItem>
          )}
        </PanelSection>
        <PanelSection title="账号时长">
          <div>
            会员状态：{account.membership_status === "available"
              ? account.time_paused ? "已暂停" : "正常计时"
              : account.membership_status === "error" ? "读取失败" : "未读取"}
          </div>
          <div>剩余时长：{formatDuration(account.remaining_seconds)}</div>
          {account.membership_end_time && <div>到期时间：{account.membership_end_time}</div>}
          {account.membership_status === "error" && (
            <div role="alert">账号令牌未通过会员接口校验，不会执行暂停或恢复。</div>
          )}
          <ButtonItem
            layout="below"
            disabled={busy || account.membership_status !== "available" || account.time_paused === undefined}
            onClick={() => void run(() => setTimePaused(!account.time_paused))}
          >
            {account.time_paused ? "恢复时长" : "暂停时长"}
          </ButtonItem>
          <ButtonItem layout="below" disabled={busy} onClick={() => void run(refreshAccount)}>
            刷新账号状态
          </ButtonItem>
        </PanelSection>
        <PanelSection>
          <ButtonItem layout="below" disabled={busy || account.accelerating} onClick={() => void run(logout)}>
            退出登录
          </ButtonItem>
          {message && <div role="status">{message}</div>}
        </PanelSection>
      </>
    );
  }

  return (
    <PanelSection title="赛博账号验证码登录">
      <div>使用官方 Mac 客户端的短信验证码登录协议。登录令牌仅保存在这台 Steam Deck 上。</div>
      <div style={{ marginTop: "10px" }}>
        <TextField
          label="国际区号"
          description="中国大陆手机号填写 86"
          value={areaCode}
          onChange={(event) => setAreaCode(event.target.value.replace(/[^0-9+]/g, "").slice(0, 5))}
          disabled={busy}
        />
      </div>
      <div style={{ marginTop: "8px" }}>
        <TextField
          label="手机号"
          value={phone}
          onChange={(event) => setPhone(event.target.value.replace(/[^0-9 ]/g, "").slice(0, 24))}
          disabled={busy}
        />
      </div>
      <ButtonItem
        layout="below"
        disabled={busy || codeCountdown > 0 || phone.replace(/\s+/g, "").length < 5}
        onClick={() => void requestCode()}
      >
        {codeRequestState === "sending"
          ? "正在发送短信…"
          : codeCountdown > 0
            ? `已触发发送 · ${codeCountdown} 秒后可重试`
            : "获取短信验证码"}
      </ButtonItem>
      {codeMessage && (
        <div
          role={codeRequestState === "error" ? "alert" : "status"}
          style={{
            marginTop: "6px",
            color: codeRequestState === "error" ? "#ff8080" : "#8fe388",
            fontSize: "13px",
          }}
        >
          {codeMessage}
        </div>
      )}
      <div style={{ marginTop: "8px" }}>
        <TextField
          label="短信验证码"
          value={code}
          onChange={(event) => setCode(event.target.value.replace(/\D/g, "").slice(0, 8))}
          disabled={busy}
        />
      </div>
      <ButtonItem
        layout="below"
        disabled={busy || code.length < 4 || phone.replace(/\s+/g, "").length < 5}
        onClick={() => void submitLogin()}
      >
        登录
      </ButtonItem>
      {message && <div role="status">{message}</div>}
    </PanelSection>
  );
}

export default definePlugin(() => ({
  name: "UmeYc-Saibo-VPN",
  titleView: <div>赛博加速器</div>,
  icon: <FaShieldAlt />,
  content: <SaiboPanel />,
}));
