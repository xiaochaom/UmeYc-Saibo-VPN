import { callable, definePlugin } from "@decky/api";
import { ButtonItem, PanelSection } from "@decky/ui";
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
type QrSession = { ok: boolean; message: string; session_id?: string; image?: string };
type QrStatus = Result & { status: "waiting" | "scanned" | "logged_in" | "expired" | "error" };

const getAccount = callable<[], Account>("get_account");
const startQrLogin = callable<[], QrSession>("start_qr_login");
const getQrLoginStatus = callable<[string], QrStatus>("get_qr_login_status");
const cancelQrLogin = callable<[string], void>("cancel_qr_login");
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
  const [sessionId, setSessionId] = useState("");
  const [qrImage, setQrImage] = useState("");
  const [qrObjectUrl, setQrObjectUrl] = useState("");
  const [qrLoaded, setQrLoaded] = useState(false);
  const [qrLoadFailed, setQrLoadFailed] = useState(false);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const [games, setGames] = useState<Game[]>([]);
  const [catalogLoaded, setCatalogLoaded] = useState(false);

  useEffect(() => {
    void getAccount().then(setAccount).catch(() => setMessage("读取账号状态失败。"));
  }, []);

  useEffect(() => {
    if (!qrImage) {
      setQrObjectUrl("");
      setQrLoaded(false);
      setQrLoadFailed(false);
      return;
    }
    try {
      const [header, encoded] = qrImage.split(",", 2);
      const mediaType = header.match(/^data:([^;]+);base64$/)?.[1];
      if (!mediaType || !encoded) throw new Error("invalid image data");
      const binary = window.atob(encoded);
      const bytes = new Uint8Array(binary.length);
      for (let index = 0; index < binary.length; index += 1) {
        bytes[index] = binary.charCodeAt(index);
      }
      const objectUrl = URL.createObjectURL(new Blob([bytes], { type: mediaType }));
      setQrObjectUrl(objectUrl);
      setQrLoaded(false);
      setQrLoadFailed(false);
      return () => URL.revokeObjectURL(objectUrl);
    } catch {
      setQrObjectUrl("");
      setQrLoaded(false);
      setQrLoadFailed(true);
    }
  }, [qrImage]);

  useEffect(() => {
    if (!sessionId || account.logged_in) return;
    let active = true;
    const timer = window.setInterval(() => {
      void getQrLoginStatus(sessionId).then((result) => {
        if (!active) return;
        setMessage(result.message);
        if (result.account) setAccount(result.account);
        if (["logged_in", "expired", "error"].includes(result.status)) {
          setSessionId("");
          setQrImage("");
        }
      }).catch(() => setMessage("查询扫码状态失败。"));
    }, 2000);
    return () => {
      active = false;
      window.clearInterval(timer);
    };
  }, [sessionId, account.logged_in]);

  async function createQr() {
    setBusy(true);
    setMessage("");
    try {
      if (sessionId) await cancelQrLogin(sessionId);
      const result = await startQrLogin();
      setMessage(result.message);
      setSessionId(result.session_id || "");
      setQrImage(result.image || "");
    } catch {
      setMessage("二维码获取失败，请检查网络后重试。");
    } finally {
      setBusy(false);
    }
  }

  async function run(action: () => Promise<Result>) {
    setBusy(true);
    setMessage("");
    try {
      const result = await action();
      setMessage(result.message);
      if (result.account) setAccount(result.account);
      return result.ok;
    } catch {
      setMessage("请求失败，请检查网络后重试。");
      return false;
    } finally {
      setBusy(false);
    }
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
            <div role="alert">当前扫码凭据未通过会员接口校验，不会执行暂停或恢复。</div>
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
    <PanelSection title="赛博账号扫码登录">
      <div>使用微信扫描二维码完成登录。登录令牌仅保存在这台 Steam Deck 上。</div>
      {qrObjectUrl && (
        <div style={{ width: "100%", padding: "12px 0", textAlign: "center" }}>
          <img
            src={qrObjectUrl}
            alt="微信登录二维码"
            onLoad={() => setQrLoaded(true)}
            onError={() => setQrLoadFailed(true)}
            style={{
              display: "block",
              width: "min(100%, 280px)",
              height: "auto",
              aspectRatio: "1 / 1",
              objectFit: "contain",
              margin: "0 auto",
              background: "white",
            }}
          />
          <div style={{ marginTop: "6px", fontSize: "12px" }}>
            {qrLoaded ? "二维码已加载，请用微信扫描。" : "正在显示二维码…"}
          </div>
        </div>
      )}
      {qrLoadFailed && <div role="alert">二维码图片显示失败，请点击刷新二维码。</div>}
      <ButtonItem layout="below" disabled={busy} onClick={() => void createQr()}>
        {qrImage ? "刷新二维码" : "获取登录二维码"}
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
