import { callable, definePlugin } from "@decky/api";
import { ButtonItem, PanelSection, TextField } from "@decky/ui";
import { useEffect, useState } from "react";
import { FaShieldAlt } from "react-icons/fa";

type Account = { logged_in: boolean; account?: string };
type Result = { ok: boolean; message: string; account?: Account };

const getAccount = callable<[], Account>("get_account");
const requestCode = callable<[string, string], Result>("request_login_code");
const login = callable<[string, string, string, string], Result>("login");
const logout = callable<[], Result>("logout");

function SaiboPanel() {
  const [account, setAccount] = useState<Account>({ logged_in: false });
  const [phone, setPhone] = useState("");
  const [areaCode, setAreaCode] = useState("86");
  const [password, setPassword] = useState("");
  const [smsCode, setSmsCode] = useState("");
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    void getAccount().then(setAccount).catch(() => setMessage("读取账号状态失败。"));
  }, []);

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
      <PanelSection title="赛博加速器">
        <div>已登录：{account.account || "赛博账号"}</div>
        <div>SteamOS 加速连接尚未接入。</div>
        <ButtonItem layout="below" disabled={busy} onClick={() => void run(logout)}>
          退出登录
        </ButtonItem>
        {message && <div role="status">{message}</div>}
      </PanelSection>
    );
  }

  return (
    <PanelSection title="赛博加速器登录">
      <div>使用赛博账号登录。账号信息仅保存在这台 Steam Deck 上。</div>
      <TextField label="手机号" value={phone} disabled={busy} onChange={(event) => setPhone(event.target.value)} />
      <TextField label="区号" value={areaCode} disabled={busy} onChange={(event) => setAreaCode(event.target.value)} />
      <ButtonItem
        layout="below"
        disabled={busy || !phone.trim() || !areaCode.trim()}
        onClick={() => void run(() => requestCode(phone.trim(), areaCode.trim()))}
      >
        获取短信验证码
      </ButtonItem>
      <TextField label="短信验证码" value={smsCode} disabled={busy} onChange={(event) => setSmsCode(event.target.value)} />
      <ButtonItem
        layout="below"
        disabled={busy || !phone.trim() || !smsCode.trim()}
        onClick={() => void run(() => login(phone.trim(), areaCode.trim(), "sms", smsCode.trim()))}
      >
        验证码登录
      </ButtonItem>
      <TextField label="密码" value={password} bIsPassword disabled={busy} onChange={(event) => setPassword(event.target.value)} />
      <ButtonItem
        layout="below"
        disabled={busy || !phone.trim() || !password}
        onClick={() => void run(() => login(phone.trim(), areaCode.trim(), "password", password))}
      >
        密码登录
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
