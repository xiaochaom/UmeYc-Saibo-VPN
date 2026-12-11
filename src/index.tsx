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
type Node = {
  line_id: string;
  name: string;
  area_id: string;
  ping?: number;
  is_default: boolean;
  protocol_type: string;
};
type NodeCatalog = { ok: boolean; message: string; nodes: Node[] };
type CodeRequestState = "idle" | "sending" | "sent" | "error";

const getAccount = callable<[], Account>("get_account");
const sendLoginCode = callable<[string, string], Result>("send_login_code");
const loginWithCode = callable<[string, string, string], Result>("login_with_code");
const logout = callable<[], Result>("logout");
const refreshAccount = callable<[], Result>("refresh_account");
const setTimePaused = callable<[boolean], Result>("set_time_paused");
const setAcceleration = callable<[boolean], Result>("set_acceleration");
const getGameCatalog = callable<[string], GameCatalog>("get_game_catalog");
const getGameZones = callable<[string], GameCatalog>("get_game_zones");
const selectGame = callable<[Game], Result>("select_game");
const clearGameSelection = callable<[], Result>("clear_game_selection");
const getNodes = callable<[], NodeCatalog>("get_nodes");
const selectNode = callable<[Node], Result>("select_node");

function formatDuration(seconds?: number) {
  if (seconds === undefined || !Number.isFinite(seconds) || seconds < 0) return "未读取";
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor((seconds % 3600) / 60);
  return `${hours} 小时 ${minutes} 分钟`;
}

function formatEndTime(value?: string) {
  if (!value) return "";
  if (/^\d{10}$/.test(value)) {
    return new Date(Number(value) * 1000).toLocaleString("zh-CN", {
      timeZone: "Asia/Shanghai",
      hour12: false,
    });
  }
  return value;
}

function digitsOnly(value: string) {
  return value.replace(/\D/g, "");
}

function SaiboPanel() {
  const [account, setAccount] = useState<Account>({ logged_in: false });
  const [phone, setPhone] = useState("");
  const [code, setCode] = useState("");
  const [codeCountdown, setCodeCountdown] = useState(0);
  const [codeRequestState, setCodeRequestState] = useState<CodeRequestState>("idle");
  const [codeMessage, setCodeMessage] = useState("");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [games, setGames] = useState<Game[]>([]);
  const [catalogLoaded, setCatalogLoaded] = useState(false);
  const [gameKeywords, setGameKeywords] = useState("");
  const [openedGame, setOpenedGame] = useState<Game | null>(null);
  const [zones, setZones] = useState<Game[]>([]);
  const [catalogError, setCatalogError] = useState(false);
  const [zonesLoaded, setZonesLoaded] = useState(false);
  const [nodes, setNodes] = useState<Node[]>([]);
  const [nodesLoaded, setNodesLoaded] = useState(false);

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
    const normalizedPhone = digitsOnly(phone);
    setBusy(true);
    setMessage("");
    setCode("");
    setCodeRequestState("sending");
    setCodeMessage("请求已触发，正在联系赛博短信服务…");
    try {
      const result = await sendLoginCode(normalizedPhone, "86");
      setCodeMessage(result.message);
      if (result.ok) {
        setCodeRequestState("sent");
        setCodeCountdown(60);
        setCodeMessage(`${result.message} 请只输入本次收到的最新验证码。`);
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
    const normalizedPhone = digitsOnly(phone);
    const normalizedCode = digitsOnly(code);
    const ok = await run(() => loginWithCode(normalizedPhone, normalizedCode, "86"));
    if (ok) setCode("");
  }

  async function loadGames() {
    setBusy(true);
    setMessage("");
    setOpenedGame(null);
    setZones([]);
    setZonesLoaded(false);
    setGames([]);
    setCatalogLoaded(false);
    setCatalogError(false);
    try {
      const result = await getGameCatalog(gameKeywords.trim());
      setGames(result.games || []);
      setCatalogLoaded(true);
      setCatalogError(!result.ok);
      setMessage(result.message);
    } catch {
      setCatalogLoaded(true);
      setCatalogError(true);
      setMessage("游戏目录读取失败，请检查网络后重试。");
    } finally {
      setBusy(false);
    }
  }

  async function loadZones(game: Game) {
    setBusy(true);
    setOpenedGame(game);
    setZones([]);
    setZonesLoaded(false);
    setMessage("正在读取区服…");
    try {
      const result = await getGameZones(game.game_id);
      setZones(result.games || []);
      setZonesLoaded(result.ok);
      setMessage(result.message);
    } catch {
      setMessage("区服读取失败，请返回游戏列表重试。");
    } finally {
      setBusy(false);
    }
  }

  async function loadNodes() {
    setBusy(true);
    setMessage("正在读取赛博线路…");
    setNodes([]);
    setNodesLoaded(false);
    try {
      const result = await getNodes();
      setNodes(result.nodes || []);
      setNodesLoaded(result.ok);
      setMessage(result.message);
    } catch {
      setMessage("节点列表读取失败，请稍后重试。");
    } finally {
      setBusy(false);
    }
  }

  if (account.logged_in) {
    return (
      <>
        <PanelSection title="账号时长">
          <div>已登录：{account.account || "赛博账号"}</div>
          <div>
            会员状态：{account.membership_status === "available"
              ? account.time_paused ? "已暂停" : "正常计时"
              : account.membership_status === "error" ? "读取失败" : "未读取"}
          </div>
          <div>剩余时长：{formatDuration(account.remaining_seconds)}</div>
          {account.membership_end_time && <div>到期时间：{formatEndTime(account.membership_end_time)}</div>}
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
        <PanelSection title="赛博加速器">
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
          {account.selected_zone && (
            <ButtonItem layout="below" disabled={busy || account.accelerating} onClick={() => void loadNodes()}>
              {nodesLoaded ? "刷新节点" : "读取可用节点"}
            </ButtonItem>
          )}
          {nodes.map((node) => (
            <ButtonItem
              key={node.line_id}
              layout="below"
              disabled={busy || account.accelerating}
              onClick={() => void run(() => selectNode(node))}
            >
              {node.name}
              {node.ping !== undefined ? ` · ${node.ping} ms` : ""}
              {node.is_default ? " · 推荐" : ""}
              {account.selected_node?.line_id === node.line_id ? " · 已选择" : ""}
            </ButtonItem>
          ))}
          {nodesLoaded && nodes.length === 0 && <div>当前区服暂时没有可用节点。</div>}
        </PanelSection>
        <PanelSection title="游戏与区服">
          <TextField
            label="搜索 Windows 游戏库"
            description="例如：Apex、绝地求生、英雄联盟"
            value={gameKeywords}
            onChange={(event) => setGameKeywords(event.target.value)}
            disabled={busy}
          />
          <ButtonItem layout="below" disabled={busy} onClick={() => void loadGames()}>
            {gameKeywords.trim() ? "搜索游戏" : catalogLoaded ? "刷新热门游戏" : "读取热门游戏"}
          </ButtonItem>
          {!openedGame && games.map((game) => (
            <ButtonItem
              key={`${game.game_id}:${game.game_zone_id}:${game.server_id}`}
              layout="below"
              disabled={busy}
              onClick={() => void loadZones(game)}
            >
              {game.name}{game.server_name ? ` · ${game.server_name}` : ""}
            </ButtonItem>
          ))}
          {catalogLoaded && !catalogError && games.length === 0 && (
            <div>官方游戏库没有匹配结果，请换一个中文名或英文名。</div>
          )}
          {openedGame && (
            <>
              <div>{openedGame.name} · 选择区服</div>
              {zones.map((zone) => (
                <ButtonItem
                  key={`${zone.game_id}:${zone.game_zone_id}:${zone.server_id}`}
                  layout="below"
                  disabled={busy || account.accelerating}
                  onClick={() => void run(() => selectGame(zone))}
                >
                  {zone.server_name || `区服 ${zone.game_zone_id}`}
                  {account.selected_zone?.game_zone_id === zone.game_zone_id ? " · 已选择" : ""}
                </ButtonItem>
              ))}
              {zonesLoaded && zones.length === 0 && <div>该游戏暂时没有可选区服。</div>}
              <ButtonItem layout="below" disabled={busy} onClick={() => setOpenedGame(null)}>
                返回游戏列表
              </ButtonItem>
            </>
          )}
          {(account.selected_game || account.selected_zone || account.selected_node) && (
            <ButtonItem layout="below" disabled={busy || account.accelerating} onClick={() => void run(clearGameSelection)}>
              清除选择
            </ButtonItem>
          )}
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
      <div>使用官方 Windows 5.3.8 客户端的短信验证码登录协议。登录令牌仅保存在这台 Steam Deck 上。</div>
      <div style={{ marginTop: "10px" }}>国际区号：+86</div>
      <div style={{ marginTop: "8px" }}>
        <TextField
          label="手机号"
          description="可直接用 Steam + X 呼出键盘；输入完成后再获取验证码"
          value={phone}
          onChange={(event) => setPhone(event.target.value)}
          inputMode="numeric"
          bShowClearAction
          disabled={busy}
        />
      </div>
      <ButtonItem
        layout="below"
        disabled={busy || codeCountdown > 0 || digitsOnly(phone).length < 5}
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
          description="点选后使用 Steam + X 呼出原生键盘"
          value={code}
          onChange={(event) => setCode(event.target.value)}
          inputMode="numeric"
          bShowClearAction
          disabled={busy}
        />
      </div>
      <ButtonItem
        layout="below"
        disabled={busy || digitsOnly(code).length < 4 || digitsOnly(phone).length < 5}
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
