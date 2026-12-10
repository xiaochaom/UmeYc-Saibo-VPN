import { callable, definePlugin } from "@decky/api";
import { ButtonItem, PanelSection } from "@decky/ui";
import { useEffect, useState } from "react";
import { FaShieldAlt } from "react-icons/fa";

type Account = {
  logged_in: boolean;
  account?: string;
  time_paused?: boolean;
  accelerating?: boolean;
};
type Result = { ok: boolean; message: string; account?: Account };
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

function SaiboPanel() {
  const [account, setAccount] = useState<Account>({ logged_in: false });
  const [sessionId, setSessionId] = useState("");
  const [qrImage, setQrImage] = useState("");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    void getAccount().then(setAccount).catch(() => setMessage("读取账号状态失败。"));
  }, []);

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

  if (account.logged_in) {
    return (
      <>
        <PanelSection title="赛博加速器">
          <div>已登录：{account.account || "赛博账号"}</div>
          <div>加速状态：{account.accelerating ? "已启用" : "未启用"}</div>
          <ButtonItem
            layout="below"
            disabled={busy}
            onClick={() => void run(() => setAcceleration(!account.accelerating))}
          >
            {account.accelerating ? "停止加速" : "启用加速"}
          </ButtonItem>
        </PanelSection>
        <PanelSection title="账号时长">
          <div>会员时长：{account.time_paused === undefined ? "未读取" : account.time_paused ? "已暂停" : "正常计时"}</div>
          <ButtonItem
            layout="below"
            disabled={busy || account.time_paused === undefined}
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
      {qrImage && (
        <img
          src={qrImage}
          alt="微信登录二维码"
          style={{ display: "block", width: "240px", height: "240px", margin: "12px auto" }}
        />
      )}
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
