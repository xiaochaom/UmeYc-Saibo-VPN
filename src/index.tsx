import { callable, definePlugin, toaster } from "@decky/api";
import {
  ButtonItem, DialogButton, DialogHeader, DropdownItem, Focusable, ModalRoot, Navigation,
  PanelSection, PanelSectionRow, QuickAccessTab, Router, TextField, ToggleField, beforePatch, replacePatch, showModal,
} from "@decky/ui";
import { useEffect, useState } from "react";
import { FaCog } from "react-icons/fa";
import { headerIndicator, SaiboLogo } from "./indicator";

type Game = {
  game_id: string; game_zone_id: string; server_id: string;
  name: string; en_name: string; server_name: string;
};
type Local = { key: string; name: string; shortcut?: boolean };
type Shortcut = { appid: number; data?: { strAppName?: string } };
type Line = { line_id: string; name: string; is_default: boolean; ping?: number };
type Profile = { name: string; game: Game; line_id: string; line_name: string; enabled: boolean };
type Balance = { pausable: number; fixed: number; updated: number };
type State = {
  profiles: Record<string, Profile>; logged_in: boolean; online: boolean; steam: boolean;
  active: string; game: string; line: string; notice: string; paused: string[]; game_active: boolean;
  pid: number; pause_on_lock: boolean; locked: boolean; balance: Balance | null; balance_error: boolean;
  auto_recover: boolean; recovering: string | null;
  manual: string | null; manual_seen: boolean; recent: string[];
  last_stop: { pid: number; seconds: number | null; locked: boolean; balance: Balance | null } | null;
};
const panel = callable<[boolean], State>("panel");
const setPauseOnLock = callable<[boolean], string>("set_pause_on_lock");
const setAutoRecover = callable<[boolean], string>("set_auto_recover");
const loadCatalog = callable<[], Game[]>("games");
const loadLines = callable<[Game], Line[]>("routes");
const configure = callable<[string, Profile | null], string>("configure");
const setSteam = callable<[boolean], string>("set_steam");
const startGame = callable<[string, Profile | null], string>("start_game");
const pauseGame = callable<[string, boolean], string>("pause_game");
const syncGames = callable<[number[], string | null, boolean], string>("sync_games");
const sendCode = callable<[string], void>("send_code");
const login = callable<[string, string], void>("login");
const steam = { key: "steam", name: "Steam" };
const zone = (g: Game) => [g.game_id, g.game_zone_id, g.server_id].join("/");
const label = (g: Game) => [g.name, g.server_name].filter(Boolean).join(" · ");
const norm = (s: string) => s.toLowerCase().replace(/[™®\s:：·-]/g, "").replace(/iii$/, "3");
function match(name: string, g: Game) {
  const query = norm(name);
  return !!query && [g.name, g.en_name, g.name.split("(")[0]].some(s => norm(s) === query);
}
function toast(body: string) {
  if (body) toaster.toast({ title: "赛博加速器", body, icon: <SaiboLogo />, duration: 5000, showToast: true });
}
function duration(seconds: number) {
  const days = Math.floor(seconds / 86400);
  const clock = [Math.floor(seconds / 3600) % 24, Math.floor(seconds / 60) % 60, seconds % 60]
    .map(part => String(part).padStart(2, "0")).join(":");
  return (days ? days + " 天 " : "") + clock;
}
function deduction(seconds: number | null) {
  if (seconds === null) return "本次扣减待确认";
  const minutes = Math.floor(seconds / 60);
  const remainder = seconds % 60;
  return "本次可暂停时长扣减 " + minutes + " 分钟" + (remainder ? " " + remainder + " 秒" : "");
}
function sessionToast(title: string, balance: Balance | null, charge?: string) {
  const body = <div style={{ whiteSpace: "normal", fontVariantNumeric: "tabular-nums" }}>
    {charge && <div>{charge}</div>}
    {balance ? <>
      <div>可暂停剩余 {duration(balance.pausable)}</div>
      {balance.fixed > 0 && <div>不可暂停剩余 {duration(balance.fixed)}</div>}
    </> : <div>剩余时长待确认</div>}
  </div>;
  toaster.toast({ title, body, icon: <SaiboLogo />, duration: 6000, showToast: true });
}
function describe(e: unknown) {
  return (e instanceof Error ? e.message : String(e)).split("\n")[0].slice(0, 150);
}
async function installedGames() {
  const entries = new Map<string, Local>();
  const folders = await SteamClient.InstallFolder.GetInstallFolders();
  for (const folder of folders) {
    if (folder.bIsMounted === false) continue;
    for (const app of folder.vecApps || []) {
      const name = app.strAppName;
      if (!name || /^(Proton( |-|$)|Steam Linux Runtime|Steamworks Common|Steam Deck Tools)/i.test(name)) continue;
      const key = String(app.nAppID >>> 0);
      entries.set(key, { key, name });
    }
  }
  const apps = SteamClient.Apps as unknown as { GetAllShortcuts?(): Promise<Shortcut[]> };
  for (const item of await apps.GetAllShortcuts?.() || []) {
    const key = String(item.appid >>> 0);
    const name = item.data?.strAppName;
    if (name && key !== "0" && !/^(赛博加速器|Saibo Accelerator)$/i.test(name)) {
      entries.set(key, { key, name, shortcut: true });
    }
  }
  return [...entries.values()];
}

// Opening a Steam dialog can unmount the quick access panel.
const listView = { search: "", limit: 12, focus: "", focusUntil: 0 };
let editor: ReturnType<typeof showModal> | undefined;
let settingsEditor: ReturnType<typeof showModal> | undefined;
let profiles: State["profiles"] = {};
const indicator = headerIndicator();
let lastActive: string | undefined;
let lastName = "";
let lastPid = 0;
let disposed = false;
function updateIndicator(current: State) {
  if (disposed) return;
  const name = current.profiles[current.active]?.name || current.game || "赛博";
  indicator(current.active ? name + " 加速中" : "");
  // Keep the previous session until unlock so the pause receipt is visible.
  if (!current.online || current.locked) return;
  const changed = current.active !== lastActive || current.pid !== lastPid || (!!current.active && name !== lastName);
  if (lastActive !== undefined && changed) {
    const balance = current.balance_error ? null : current.balance;
    if (lastActive) {
      const stop = current.last_stop?.pid === lastPid ? current.last_stop : null;
      const reason = stop?.locked ? " 锁屏已暂停" : " 加速已暂停";
      sessionToast(lastName + reason, stop ? stop.balance : balance, stop ? deduction(stop.seconds) : undefined);
    }
    if (current.active) sessionToast(name + " 已开启加速", balance);
  }
  lastActive = current.active;
  lastName = name;
  lastPid = current.pid;
}
async function refresh(refreshDuration = false) {
  const current = await panel(refreshDuration);
  profiles = current.profiles;
  updateIndicator(current);
  return current;
}
async function afterAction(message: unknown) {
  const current = await refresh();
  if (message && (message === current.notice || message === "配置已保存")) toast(String(message));
  return current;
}
type SettingsModalProps = { state: State; onChanged: (state: State) => void; closeModal?: () => void };
function SettingsModal({ state, onChanged, closeModal }: SettingsModalProps) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [pauseOnLock, setPauseOnLockState] = useState(state.pause_on_lock);
  const [autoRecover, setAutoRecoverState] = useState(state.auto_recover);
  async function change(kind: "lock" | "recover", value: boolean) {
    if (busy) return;
    setBusy(true);
    setError("");
    try {
      if (kind === "lock") {
        await setPauseOnLock(value);
        setPauseOnLockState(value);
      } else {
        await setAutoRecover(value);
        setAutoRecoverState(value);
      }
      onChanged(await refresh());
    } catch (e) { setError(describe(e)); }
    finally { setBusy(false); }
  }
  return <ModalRoot closeModal={closeModal} onCancel={closeModal} onEscKeypress={closeModal} bCloseAfterOK={false}>
    <Focusable flow-children="column" style={{ display: "flex", flexDirection: "column", gap: 8,
      maxHeight: "calc(100vh - 160px)", overflowY: "auto", padding: 6 }}>
      <DialogHeader>赛博加速设置</DialogHeader>
      <ToggleField label="锁屏暂停，解锁恢复" bottomSeparator="standard" checked={pauseOnLock} disabled={busy}
        description="锁屏或系统休眠时暂停加速，解锁后恢复。默认关闭。"
        onChange={value => void change("lock", value)} />
      <ToggleField label="异常断线自动恢复" bottomSeparator="standard" checked={autoRecover} disabled={busy}
        description="游戏仍在运行时自动重连。手动暂停后不会恢复。默认开启。"
        onChange={value => void change("recover", value)} />
      {error && <div role="alert" style={{ color: "#ffc28f" }}>{error}</div>}
      <DialogButton disabled={busy} onClick={closeModal}>关闭</DialogButton>
    </Focusable>
  </ModalRoot>;
}
type ProfileModalProps = {
  local: Local; options: Game[]; saved?: Profile; matched?: Game;
  canStart: boolean;
  onSaved: (state: State) => void; closeModal?: () => void;
};
function ProfileModal({ local, options, saved, matched, canStart, onSaved, closeModal }: ProfileModalProps) {
  const isSteam = local.key === steam.key;
  const [game, setGame] = useState(saved?.game || matched);
  const [enabled, setEnabled] = useState(saved?.enabled ?? true);
  const [line, setLine] = useState({ id: saved?.line_id || "", name: saved?.line_name || "" });
  const [lines, setLines] = useState<Line[]>([]);
  const [loading, setLoading] = useState(!!game);
  const [routeError, setRouteError] = useState("");
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");

  useEffect(() => {
    if (!game) return;
    let current = true;
    void loadLines(game).then(result => {
      if (current) setLines(result);
    }).catch(e => {
      if (current) setRouteError(describe(e));
    }).finally(() => { if (current) setLoading(false); });
    return () => { current = false; };
  }, [game]);

  function selectGame(id: string) {
    const next = options.find(g => zone(g) === id);
    if (!next || (game && zone(game) === id)) return;
    setLine({ id: "", name: "" });
    setLines([]);
    setLoading(true);
    setRouteError("");
    setError("");
    setGame(next);
  }
  const draft = game ? { name: local.name, game, enabled, line_id: line.id, line_name: line.name } : null;
  async function save(profile: Profile | null, start = false) {
    if (saving) return;
    setSaving(true);
    setError("");
    let message: string;
    try { message = start ? await startGame(local.key, profile) : await configure(local.key, profile); }
    catch (e) { setError(describe(e)); setSaving(false); return; }
    // A failed status refresh must not prompt a second write.
    try { onSaved(await afterAction(message || (profile ? "配置已保存" : ""))); }
    catch (e) { toast("配置已更新，刷新状态失败 · " + describe(e)); }
    closeModal?.();
  }
  const cancel = () => { if (!saving) closeModal?.(); };
  const choices = lines.map(x => ({ data: String(x.line_id),
    label: x.name + (x.ping ? " · " + x.ping + " ms" : "") + (x.is_default ? " · 推荐" : "") }));
  if (line.id && !choices.some(x => x.data === line.id)) choices.unshift({ data: line.id, label: line.name || line.id });
  const button = { flex: 1, minWidth: 0 };
  return <ModalRoot closeModal={cancel} onCancel={cancel} onEscKeypress={cancel} bCloseAfterOK={false}
    bCancelDisabled={saving} bDisableBackgroundDismiss={saving}>
    <Focusable flow-children="column" style={{ display: "flex", flexDirection: "column", gap: 8,
      maxHeight: "calc(100vh - 160px)", overflowY: "auto", padding: 6 }}>
      <DialogHeader style={{ overflowWrap: "anywhere" }}>{isSteam ? "Steam 加速线路" : local.name + " · 加速设置"}</DialogHeader>
      {!isSteam && <DropdownItem label="加速目标与区服" layout="below" disabled={saving || !options.length}
        rgOptions={options.map(g => ({ data: zone(g), label: label(g) }))} selectedOption={game && zone(game)}
        strDefaultLabel={game ? label(game) : options.length ? "选择赛博游戏" : "请关闭弹窗并重新扫描"}
        onChange={item => selectGame(item.data)} />}
      {game && <DropdownItem label="线路" layout="below" disabled={saving || loading} selectedOption={line.id}
        description={loading ? "正在读取可用线路…" : routeError || undefined}
        rgOptions={[{ data: "", label: "自动推荐" }, ...choices]}
        onChange={item => setLine({ id: item.data, name: lines.find(x => String(x.line_id) === item.data)?.name || "" })} />}
      {!isSteam && <ToggleField label="自动加速" checked={enabled} disabled={saving} bottomSeparator="standard"
        description="启动游戏时加速，退出后停止" onChange={setEnabled} />}
      {error && <div role="alert" style={{ color: "#ffc28f" }}>{error}</div>}
      {!isSteam && canStart && <DialogButton disabled={saving || !draft}
        onClick={() => void save(draft, true)}>保存并立即加速</DialogButton>}
      <Focusable flow-children="row" style={{ display: "flex", gap: 10 }}>
        <DialogButton style={button} disabled={saving || !draft} onClick={() => void save(draft)}>
          {saving ? "正在保存…" : "保存配置"}</DialogButton>
        <DialogButton style={button} disabled={saving} onClick={cancel}>取消</DialogButton>
      </Focusable>
      {saved && !isSteam && <DialogButton disabled={saving} onClick={() => void save(null)}>移除配置</DialogButton>}
    </Focusable>
  </ModalRoot>;
}

function Panel() {
  const [state, setState] = useState<State>();
  const [games, setGames] = useState<Local[]>([]);
  const [catalog, setCatalog] = useState<Game[]>([]);
  const [search, setSearch] = useState(listView.search);
  const [limit, setLimit] = useState(listView.limit);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [phone, setPhone] = useState("");
  const [code, setCode] = useState("");
  const [sent, setSent] = useState(false);

  async function run(action: () => Promise<unknown>) {
    setBusy(true);
    setError("");
    try {
      const message = await action();
      setState(await afterAction(message));
    } catch (e) { setError(describe(e)); }
    finally { setBusy(false); }
  }
  async function scan() {
    setGames(await installedGames());
    setCatalog(await loadCatalog());
  }
  useEffect(() => {
    let active = true;
    async function update(fetchBalance = false) {
      try {
        const snapshot = await refresh(fetchBalance);
        if (active) setState(snapshot);
      } catch (e) { if (active) setError(describe(e)); }
    }
    void update(true);
    const interval = window.setInterval(update, 4000);
    return () => { active = false; window.clearInterval(interval); };
  }, []);
  useEffect(() => {
    if (state?.logged_in) void run(scan);
  }, [state?.logged_in]);
  async function refreshTime() {
    setBusy(true);
    setError("");
    try { setState(await refresh(true)); }
    catch (e) { setError(describe(e)); }
    finally { setBusy(false); }
  }
  useEffect(() => {
    if (!busy && state?.logged_in && listView.focus && !editor) restoreFocus();
  }, [busy, state, games]);
  const info = error || state?.notice;
  const gameKey = state?.recovering || state?.manual || (state?.active !== "steam" && state?.active !== "external" ? state?.active : "");
  const canStart = !state?.game_active && state?.active !== "external" && !state?.locked;
  function openSettings() {
    if (!state) return;
    if (settingsEditor) return;
    settingsEditor = showModal(<SettingsModal state={state} onChanged={setState} />, undefined, {
      strTitle: "赛博加速设置", bNeverPopOut: true, fnOnClose: () => { settingsEditor = undefined; },
    });
  }
  const status = <PanelSection>
    <PanelSectionRow>
      <Focusable flow-children="row" style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 8 }}>
        <div style={{ fontSize: 18, fontWeight: 600 }}>赛博加速器</div>
        <DialogButton aria-label="赛博加速设置" disabled={busy} onClick={openSettings}
          style={{ width: 44, minWidth: 44, height: 44, padding: 0, display: "flex", alignItems: "center", justifyContent: "center" }}>
          <FaCog style={{ display: "block", margin: 0 }} />
        </DialogButton>
      </Focusable>
    </PanelSectionRow>
    <PanelSectionRow>
      <div style={{ padding: "6px 0", overflowWrap: "anywhere" }}>
        {!state ? "正在连接…" : !state.online ? "后台服务不可用" : !state.logged_in ? "请登录赛博账号" :
          state.active ? <><b style={{ color: "#96e8bf" }}>{state.game} 加速中</b>
            <div>{state.line}{state.active === "external" && " · 外部会话"}</div></> :
            state.recovering ? "正在恢复 " + state.profiles[state.recovering]?.name + " 加速…" : "当前未加速"}
        {state?.manual && !state.manual_seen && state.active === state.manual &&
          <div style={{ marginTop: 6 }}>游戏尚未启动，加速正在计时。不玩时请手动暂停。</div>}
        {info && <div role="alert" style={{ color: "#ffc28f", marginTop: 6 }}>{info}</div>}
      </div>
    </PanelSectionRow>
    {gameKey && <ButtonItem disabled={busy} layout="below"
      onClick={() => void run(() => pauseGame(gameKey, true))}>暂停本局加速</ButtonItem>}
    {state?.paused.map(key => <ButtonItem key={key} disabled={busy || !canStart} layout="below" onClick={() => void run(() => pauseGame(key, false))}>
      恢复 {state.profiles[key]?.name} 加速
    </ButtonItem>)}
  </PanelSection>;
  if (!state?.online) return status;
  if (!state.logged_in) return <>{status}<PanelSection title="短信登录">
    <TextField label="手机号（+86）" value={phone} inputMode="numeric" onChange={e => { setPhone(e.target.value.replace(/\D/g, "").slice(0, 11)); setSent(false); }} />
    <ButtonItem layout="below" disabled={busy || phone.length !== 11} onClick={() => void run(async () => {
      await sendCode(phone); setSent(true);
    })}>{sent ? "重新发送验证码" : "获取验证码"}</ButtonItem>
    <TextField label="验证码" inputMode="numeric" value={code} onChange={e => setCode(e.target.value.replace(/\D/g, "").slice(0, 6))} />
    <ButtonItem layout="below" disabled={busy || phone.length !== 11 || code.length < 4} onClick={() => void run(async () => {
      await login(phone, code); setCode(""); setPhone("");
    })}>登录</ButtonItem>
  </PanelSection></>;

  const options = catalog.filter(g => g.name.toLowerCase() !== "steam" && g.game_id !== "1199");
  const steamTarget = catalog.find(g => g.game_id === "1199" || g.name.toLowerCase() === "steam");
  const steamLocked = state.game_active || state.active === "external";
  function edit(local: Local, matched?: Game) {
    if (editor) return;
    listView.focus = "";
    editor = showModal(<ProfileModal local={local} saved={state?.profiles[local.key]} matched={matched}
      options={options} canStart={canStart} onSaved={setState} />, undefined, {
      strTitle: local.name + " · 加速设置", bNeverPopOut: true,
      fnOnClose: () => {
        editor = undefined;
        if (disposed || screenLocked()) return;
        listView.focus = local.key;
        listView.focusUntil = Date.now() + 6000;
        window.requestAnimationFrame(() => {
          if (disposed || editor || screenLocked()) return;
          if (!document.querySelector("[data-saibo-entry]")?.getClientRects().length) {
            Navigation.OpenQuickAccessMenu(QuickAccessTab.Decky);
          }
          restoreFocus();
        });
      },
    });
  }

  // Integer-like Steam IDs are enumerated numerically by JavaScript.
  const recent = new Map((state.recent || []).map((key, index) => [key, index]));
  const configured = Object.entries(state.profiles).filter(([key]) => key !== "steam")
    .sort(([a], [b]) => (recent.get(a) ?? recent.size) - (recent.get(b) ?? recent.size));
  const available = games.filter(g => !state.profiles[g.key] && norm(g.name).includes(norm(search)))
    .map(local => ({ local, game: options.find(g => match(local.name, g)) }))
    .sort((a, b) => Number(!!b.game) - Number(!!a.game) || a.local.name.localeCompare(b.local.name, "zh"));
  return <>{status}
    <PanelSection title="剩余时长">
      <PanelSectionRow>
        <div style={{ fontVariantNumeric: "tabular-nums", lineHeight: 1.6 }}>
          <div>可暂停　 {state.balance ? duration(state.balance.pausable) : "—"}</div>
          <div>不可暂停 {state.balance ? duration(state.balance.fixed) : "—"}</div>
          {state.balance_error && <div style={{ color: "#ffc28f" }}>刷新失败，余额待确认</div>}
        </div>
      </PanelSectionRow>
      <ButtonItem layout="below" bottomSeparator="standard" disabled={busy} onClick={() => void refreshTime()}
        description={state.balance ? "更新于 " + new Date(state.balance.updated * 1000).toLocaleTimeString("zh-CN", { hour12: false }) : ""}>刷新时长</ButtonItem>
    </PanelSection>
    <PanelSection title="Steam 加速">
      <PanelSectionRow>
        <Focusable flow-children="row" style={{ display: "flex", gap: 8 }}>
          <DialogButton style={{ flex: 1, minWidth: 0, whiteSpace: "nowrap" }} disabled={busy || steamLocked}
            onClick={() => void run(() => setSteam(!state.steam))}>{state.steam ? "暂停加速" : "开启加速"}</DialogButton>
          <DialogButton style={{ flex: 1, minWidth: 0, whiteSpace: "nowrap" }} disabled={busy || steamLocked || !(steamTarget || state.profiles.steam)}
            onClick={() => edit(steam, steamTarget)}><span data-saibo-entry="steam">选择线路</span></DialogButton>
        </Focusable>
      </PanelSectionRow>
    </PanelSection>
    {!!configured.length && <PanelSection title="已配置游戏">
      {configured.map(([key, p]) => <PanelSectionRow key={key}>
        <div style={{ padding: "8px 0" }}>
          <Focusable flow-children="row" style={{ display: "flex", gap: 8 }}>
            <DialogButton disabled={busy} style={{ flex: 1, minWidth: 0, textAlign: "left" }}
              onClick={() => edit({ key, name: p.name })}>
              <span data-saibo-entry={key} style={{ display: "block", overflow: "hidden", whiteSpace: "nowrap", textOverflow: "ellipsis" }}>{p.name}</span>
            </DialogButton>
            <DialogButton disabled={busy || (gameKey !== key && !canStart)} style={{ width: "auto", minWidth: 72 }}
              onClick={() => void run(() => gameKey === key ? pauseGame(key, true) :
                state.paused.includes(key) ? pauseGame(key, false) : startGame(key, null))}>
              {gameKey === key ? "暂停" : state.paused.includes(key) ? "恢复" : "加速"}
            </DialogButton>
          </Focusable>
          <div style={{ marginTop: 5, fontSize: 13, opacity: 0.8, overflowWrap: "anywhere" }}>
            {(p.enabled ? "自动" : "手动") + " · " + label(p.game) + " · " + (p.line_name || "推荐线路")}
          </div>
        </div>
      </PanelSectionRow>)}
    </PanelSection>}
    <PanelSection title={"本地游戏 · " + games.length}>
      <TextField label="搜索本地游戏" value={search} bShowClearAction onChange={e => {
        listView.search = e.target.value;
        listView.limit = 12;
        listView.focus = "";
        setSearch(listView.search);
        setLimit(listView.limit);
      }} />
      <ButtonItem layout="below" disabled={busy} onClick={() => void run(scan)}>{busy ? "正在读取…" : "重新扫描"}</ButtonItem>
      {available.slice(0, limit).map(({ local, game }) => <ButtonItem key={local.key} layout="below" disabled={busy}
        description={(local.shortcut ? "非 Steam · " : "") + (game ? label(game) : "选择加速目标")}
        onClick={() => edit(local, game)}><span data-saibo-entry={local.key}>{local.name}</span></ButtonItem>)}
      {available.length > limit && <ButtonItem layout="below" onClick={() => {
        listView.limit = limit + 12;
        setLimit(listView.limit);
      }}>查看更多</ButtonItem>}
    </PanelSection>
  </>;
}

function restoreFocus() {
  if (!listView.focus || editor || disposed || screenLocked() || Date.now() > listView.focusUntil) return;
  const entry = document.querySelector('[data-saibo-entry="' + listView.focus + '"]');
  const button = entry?.closest<HTMLElement>('button, [role="button"], [tabindex]');
  if (!button || !button.getClientRects().length || button.matches(':disabled, [aria-disabled="true"]')) return;
  listView.focus = "";
  button.focus();
}
function running() {
  return Router.RunningApps.map(a => Number(a.appid) >>> 0);
}
function screenLocked() {
  const host = window as Window & { SuspendResumeStore?: { suspending?: boolean } };
  return Boolean(host.SuspendResumeStore?.suspending || host.securitystore?.IsLockScreenActive?.());
}
function watchGames() {
  disposed = false;
  let inFlight = false;
  const launching = new Set<string>();
  const update = async () => {
    if (disposed || inFlight) return;
    inFlight = true;
    try { await afterAction(await syncGames(running(), null, screenLocked())); }
    catch (e) { console.warn("赛博游戏状态同步失败", describe(e)); }
    finally { inFlight = false; }
  };
  void refresh().catch(e => console.warn(describe(e))).finally(update);
  const timer = window.setInterval(update, 2000);
  const signal = (locked: boolean) => {
    if (disposed) return;
    void syncGames(running(), null, locked).then(afterAction).catch(e => console.warn(describe(e)));
  };
  const lockStore = window.securitystore as { SetActiveLockScreenProps?: (props: unknown) => void } | undefined;
  const listeners: Array<() => void> = [];
  try {
    if (typeof lockStore?.SetActiveLockScreenProps === "function") {
      const patch = beforePatch(lockStore, "SetActiveLockScreenProps", args => { if (args[0]) signal(true); });
      listeners.push(() => patch.unpatch());
    }
  } catch { /* Some Steam builds expose a read-only lock store. */ }
  try {
    const prepare = SteamClient.User?.RegisterForPrepareForSystemSuspendProgress?.(() => signal(true));
    if (prepare) listeners.push(() => prepare.unregister());
    const resumed = SteamClient.System?.RegisterForOnResumeFromSuspend?.(() => signal(screenLocked()));
    if (resumed) listeners.push(() => resumed.unregister());
  } catch { /* The system sleep monitor and state checks also cover these events. */ }
  let wasLocked = screenLocked();
  const lockTimer = window.setInterval(() => {
    const locked = screenLocked();
    if (locked !== wasLocked) signal(locked);
    wasLocked = locked;
  }, 300);
  const apps = SteamClient.Apps;
  const patch = typeof apps?.RunGame === "function" ? replacePatch(apps, "RunGame", (args: unknown[]) => {
    const id = String(args[0]);
    if (!profiles[id]?.enabled) return patch?.original.apply(apps, args);
    if (launching.has(id)) return;
    launching.add(id);
    const account = window.App?.m_CurrentUser?.strSteamID;
    const launch = () => {
      if (!disposed && account === window.App?.m_CurrentUser?.strSteamID) patch?.original.apply(apps, args);
    };
    const timeout = new Promise<string>(resolve => window.setTimeout(() => resolve("加速准备超时，继续启动游戏"), 12000));
    void Promise.race([syncGames(running(), id, screenLocked()), timeout]).then(message => {
      if (message.includes("超时")) toast(message);
      else void afterAction(message).catch(e => console.warn(describe(e)));
    }).catch(e => toast(describe(e))).finally(() => {
      launching.delete(id);
      launch();
    });
  }) : undefined;
  return () => {
    disposed = true;
    editor?.Close();
    editor = undefined;
    settingsEditor?.Close();
    settingsEditor = undefined;
    indicator("");
    lastActive = undefined;
    window.clearInterval(timer);
    window.clearInterval(lockTimer);
    listeners.forEach(remove => remove());
    patch?.unpatch();
  };
}

export default definePlugin(() => {
  const stop = watchGames();
  return {
    name: "UmeYc-Saibo-VPN",
    titleView: <div>赛博加速器</div>,
    icon: <SaiboLogo />,
    content: <Panel />,
    onDismount: stop,
  };
});
