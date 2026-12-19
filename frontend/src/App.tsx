import {
  KeyOutlined, MenuOutlined, DeleteOutlined, SearchOutlined, CompassOutlined,
  BookOutlined,
  BranchesOutlined,
  CheckCircleOutlined,
  LogoutOutlined,

  PlusOutlined,
  QuestionCircleOutlined
} from "@ant-design/icons";
import { Alert, App as AntApp, Button, Drawer, Empty, Spin, Input, Popconfirm, Grid } from "antd";
import { useEffect, useRef, useState } from "react";

import { ChatComposer } from "./components/ChatComposer";
import { ConversationThread } from "./components/ConversationThread";
import type { ChatTurn } from "./components/ConversationThread";
import { HelpPanel } from "./components/HelpPanel";
import { KnowledgeManager } from "./components/KnowledgeManager";
import { LoginGate } from "./components/LoginGate";
import type { LoginGateReason } from "./components/LoginGate";
import { ModelKeys } from "./components/ModelKeys";
import { Accounts } from "./components/Accounts";
import { accountApi, getAuthWhoami } from "./lib/api";
import {
  clearSession,
  getStoredToken,
  onSessionExpired,
  saveSession
} from "./lib/auth";
import { loadHistory, flushHistory, toggleFavorite, deleteSessionHistory, listSessionHistory } from "./lib/history";
import type { SessionHistoryEntry } from "./lib/history";
import { useDeepAgentSession } from "./hooks/useDeepAgentSession";
import type { AccountRole, ConnectionState, UploadedItem } from "./types";

function connectionLabel(state: ConnectionState): string {
  const labels: Record<ConnectionState, string> = {
    connecting: "连接中",
    connected: "已连接",
    reconnecting: "重连中",
    closed: "已关闭"
  };
  return labels[state];
}

function statusLabel(status: SessionHistoryEntry["status"]): string {
  const labels: Record<SessionHistoryEntry["status"], string> = {
    running: "进行中",
    success: "已完成",
    failed: "失败",
    cancelled: "已取消",
    interrupted: "已中断"
  };
  return labels[status];
}

function formatHistoryTime(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) {
    return "";
  }
  const now = new Date();
  const sameDay = date.toDateString() === now.toDateString();
  const hm = date.toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit" });
  return sameDay ? hm : `${date.toLocaleDateString("zh-CN", { month: "numeric", day: "numeric" })} ${hm}`;
}

function createTurn(content: string): ChatTurn {
  return {
    id: crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}`,
    content,
    events: [],
    files: [],
    isRunning: true,
    result: "",
    timestamp: new Date().toISOString()
  };
}

export default function App() {
  const { message } = AntApp.useApp();
  const restored = useRef(false);
  const [menu, setMenu] = useState(false);
  const [filter, setFilter] = useState("");
  const mobile = !Grid.useBreakpoint().lg;
  const [query, setQuery] = useState("");
  const [stagedItems, setStagedItems] = useState<UploadedItem[]>([]);
  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const streamRef = useRef<HTMLElement | null>(null);

  // ---------------------------------------------------------------------------
  // 登录访问控制：checking（校验会话）→ authed（放行）/ guest（登录门遮蔽）
  // 未认证时只渲染登录界面。
  // ---------------------------------------------------------------------------
  const [authState, setAuthState] = useState<"checking" | "authed" | "guest">("checking");
  const [gateReason] = useState<LoginGateReason>(()=>sessionStorage.getItem("loginReason") as LoginGateReason || "initial");
  const [account,setAccount]=useState<{id:number;username:string}>();
  const [authEnabled, setAuthEnabled] = useState(false);
  const [role, setRole] = useState<AccountRole>("admin");

  const authed = authState === "authed";
  const session = useDeepAgentSession({ enabled: authed });

  // 启动时校验凭据：会话 token（或构建时默认凭据）是否仍被后端认可
  useEffect(() => {
    let cancelled = false;
    void (async () => {
      try {
        const res = await getAuthWhoami();
        if (cancelled) {
          return;
        }
        setAuthEnabled(res.auth_enabled);
        setRole(res.role === "assistant" ? "assistant" : "admin");
        const token=getStoredToken();
        await loadHistory(token,!!res.id);
        if(cancelled) return;
        await saveSession(token,res.role);
        if(res.id && res.username) setAccount({id:res.id,username:res.username});
        sessionStorage.removeItem("loginReason");
        setAuthState("authed");
      } catch {
        if (!cancelled) {
          setAuthState("guest");
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, []);

  // 登录失效广播（HTTP 401 / WS 1008）：立即遮蔽并提示重新登录
  useEffect(
    () =>
      onSessionExpired(() => {
        clearSession();
        sessionStorage.setItem("loginReason","expired");
        setAuthState("guest");
        window.location.reload();
      }),
    []
  );

  /** 登录门提交：校验候选令牌 → 保存会话 → 恢复原页面 */
  async function handleLogin(candidate: string) {
    const res = await getAuthWhoami(candidate);
    await loadHistory(candidate,!!res.id);
    await saveSession(candidate, res.role);
    sessionStorage.removeItem("loginReason");
    setAccount(res.id && res.username?{id:res.id,username:res.username}:undefined);
    setAuthEnabled(res.auth_enabled);
    session.resetSession();
    setTurns([]);
    setStagedItems([]);
    setQuery("");
    setRole(res.role === "assistant" ? "assistant" : "admin");
    setAuthState("authed");
  }

  /** 退出登录：立即撤销访问权限并重置会话，避免下一位使用者看到本机数据 */
  function signOut(){
    clearSession();
    sessionStorage.setItem("loginReason","logged_out");
    setAuthState("guest");
    window.location.reload();
  }

  async function handleLogout(){
    if(account){
      try {
        await flushHistory();
        await accountApi("/auth/logout","POST");
      } catch {
        message.error("未能确认服务端退出，请检查连接后重试");
        return;
      }
    }
    signOut();
  }

  const [helpOpen, setHelpOpen] = useState(false);
  const [keysOpen, setKeysOpen] = useState(false);
  const [kbOpen, setKbOpen] = useState(false);
  useEffect(() => {
    if (!kbOpen && !helpOpen) return;
    const onEscape = (event: KeyboardEvent) => {
      if (event.key === "Escape" && !event.defaultPrevented &&
          !document.querySelector(".ant-modal-wrap, .ant-select-open")) {
        setKbOpen(false);
        setHelpOpen(false);
      }
    };
    window.addEventListener("keydown", onEscape);
    return () => window.removeEventListener("keydown", onEscape);
  }, [kbOpen, helpOpen]);
  const [history, setHistory] = useState<SessionHistoryEntry[]>([]);

  useEffect(() => {
    setHistory(listSessionHistory());
  }, [session.historyVersion, authed]);

  /** 点击历史项：切回该会话，并把摘要恢复为一条已完成对话轮次 */
  useEffect(() => {
    if (!authed || restored.current) return;
    restored.current = true;
    const previous = listSessionHistory().find(e => e.threadId === session.threadId);
    if (previous && previous.status !== "running") handleResume(previous);
  }, [authed, session.threadId]);

  const visibleHistory = history.filter(entry =>
    entry.query.toLowerCase().includes(filter.trim().toLowerCase())
  );
  const busy = session.isRunning || session.isUploading || stagedItems.length > 0;
  function handleResume(entry: SessionHistoryEntry) {
    setMenu(false);
    if (entry.threadId === session.threadId && turns.length) return;
    if (busy) return;
    setQuery("");
    setStagedItems([]);
    const preview = entry.resultPreview ||
      (entry.status === "success" ? "历史会话，可继续追问" : statusLabel(entry.status));
    session.resumeThread(entry.threadId, entry.sessionPath, preview);
    setTurns([
      {
        id: entry.threadId,
        content: entry.query,
        events: [],
        files: [],
        isRunning: false,
        result:
          entry.resultPreview ||
          (entry.status === "success" ? "（历史会话，可继续追问）" : `（${statusLabel(entry.status)}）`),
        timestamp: entry.updatedAt
      }
    ]);
  }

  useEffect(() => {
    setTurns((previous) => {
      if (previous.length === 0) {
        return previous;
      }

      const latestTurn = previous[previous.length - 1];
      const nextLatestTurn = {
        ...latestTurn,
        events: session.events,
        files: session.files,
        isRunning: session.isRunning,
        result: session.result || (!session.isRunning ? latestTurn.result : "")
      };

      return [...previous.slice(0, -1), nextLatestTurn];
    });
  }, [session.events, session.files, session.isRunning, session.result]);

  useEffect(() => {
    const streamNode = streamRef.current;
    if (!streamNode) {
      return;
    }

    const frame = window.requestAnimationFrame(() => {
      streamNode.scrollTo({
        top: turns.length ? streamNode.scrollHeight : 0,
        behavior: turns.length ? "smooth" : "instant"
      });
    });
    return () => window.cancelAnimationFrame(frame);
  }, [turns]);

  async function handleSubmit() {
    if (busy) return;
    const cleanQuery = query.trim();
    if (!cleanQuery) {
      message.warning("请输入研搜任务");
      return;
    }

    if (session.connectionState !== "connected") {
      message.warning("正在连接研搜服务，请稍后发送");
      return;
    }
    const nextTurn = createTurn(cleanQuery);
    setTurns((previous) => [...previous, nextTurn]);
    setQuery("");

    try {
      await session.submitTask(cleanQuery);

    } catch (error) {
      setQuery(cleanQuery);
      setTurns((previous) =>
        previous.map((turn) =>
          turn.id === nextTurn.id
            ? {
                ...turn,
                isRunning: false,
                result: error instanceof Error ? error.message : "任务启动失败"
              }
            : turn
        )
      );
      message.error(error instanceof Error ? error.message : "任务启动失败");
    }
  }

  async function handleCancel() {
    try {
      const response = await session.cancelCurrentTask();
      message.info(response.status === "cancelling" ? "取消请求已发送，正在等待当前调用结束" : "任务已取消");
    } catch (error) {
      message.error(error instanceof Error ? error.message : "取消任务失败");
    }
  }

  async function handleUpload(items: UploadedItem[]) {
    try {
      const response = await session.uploadFiles(items);
      setStagedItems([]);
      message.success(`已上传 ${response.files.length} 个文件`);
    } catch (error) {
      message.error(error instanceof Error ? error.message : "上传失败");
    }
  }

  function handleNewSession() {
    if (busy) return;
    setMenu(false);
    setFilter("");
    session.resetSession();
    setTurns([]);
    setQuery("");
    setStagedItems([]);
  }

  const online = authed && session.connectionState === "connected";

  // 会话校验中：不渲染任何应用内容，避免未授权用户短暂窥见界面
  if (authState === "checking") {
    return (
      <div className="login-gate login-gate--checking" role="status" aria-label="正在校验登录状态">
        <Spin size="large" />
        <p className="login-checking-text">正在校验登录状态…</p>
      </div>
    );
  }

  if (!authed) return <LoginGate reason={gateReason} onLogin={handleLogin} />;
  const sidebar = (
      <aside className="chat-sidebar studio-sidebar" aria-label="会话信息">
        <div className="sidebar-brand">
          <h1><CompassOutlined /> 深度研搜</h1>
        </div>

        <Button className="new-chat-button" disabled={busy} icon={<PlusOutlined />} block onClick={handleNewSession}>
          新建研搜
        </Button>

        {/* 知识库管理入口：仅管理员可见（助理账号后端亦 403 拦截） */}
        {role === "admin" ? (
          <Button className="kb-entry-button" block icon={<BookOutlined aria-hidden />} onClick={() => { setMenu(false); setKbOpen(true); }}>
            知识库管理
          </Button>
        ) : null}

        <div className="sidebar-section sidebar-history">
          <span className="sidebar-label">历史会话</span>
          <Input allowClear prefix={<SearchOutlined />} placeholder="搜索历史问题" aria-label="搜索历史问题" value={filter} onChange={e=>setFilter(e.target.value)} />
          {visibleHistory.length === 0 ? (
            <div className="session-history-empty">
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description={filter ? "没有匹配的会话" : "提交问题后，历史会话会显示在这里"} />
            </div>
          ) : (
            <ul className="session-history-list">
              {visibleHistory.map((entry) => {
                const active = entry.threadId === session.threadId;
                return (
                  <li key={entry.threadId} className="history-row">
                    <button className="star" aria-label={entry.favorite ? "取消收藏" : "收藏"} onClick={() => {
                      toggleFavorite(entry.threadId);
                      setHistory(listSessionHistory());
                    }}>{entry.favorite ? "★" : "☆"}</button>
                    <button
                      type="button"
                      className={`session-history-item ${active ? "session-history-item--active" : ""}`}
                      disabled={busy} title={entry.query}
                      onClick={() => handleResume(entry)}
                    >

                      <span className="session-history-body">
                        <span className="session-history-title">{entry.query || "（未记录提问）"}</span>
                        <span className={`session-history-meta session-history-meta--${entry.status}`}>
                          {formatHistoryTime(entry.updatedAt)} · {statusLabel(entry.status)}
                        </span>
                      </span>
                    </button>
                    <Popconfirm title="删除这条本地历史？" okText="删除" cancelText="取消"
                      onConfirm={() => {deleteSessionHistory(entry.threadId); setHistory(listSessionHistory());}}>
                      <button disabled={active && busy} aria-label="删除历史" className="session-history-delete"><DeleteOutlined /></button>
                    </Popconfirm>
                  </li>
                );
              })}
            </ul>
          )}
        </div>

        {/* 退出登录：立即撤销访问权限并回到登录门 */}
        {account && role === "admin" && <Button className="account-entry" block icon={<KeyOutlined/>}
          onClick={()=>{setMenu(false);setKeysOpen(true);}}>模型配置</Button>}
        {account && <Accounts {...account} role={role} signOut={signOut}/>}
        {authEnabled ? <Button className="logout-button" block icon={<LogoutOutlined aria-hidden />} onClick={handleLogout}>
          退出登录
        </Button> : <div className="local-mode">本地工作空间 · 未启用登录</div>}
      </aside>
  );
  return (
    <div className="chat-app-shell min-h-dvh">
      {mobile ? <Drawer title="工作空间" placement="left" width="min(310px, 92vw)" open={menu} onClose={()=>setMenu(false)} styles={{body:{padding:0}}}>{sidebar}</Drawer> : sidebar}


      <main className="chat-main">
        <header className="chat-topbar">
          <div className="workspace-title">
            {mobile && <Button type="text" aria-label="打开侧栏" onClick={()=>setMenu(true)} icon={<MenuOutlined />} />}
            <h2>{mobile ? "深度研搜" : "研究工作台"}</h2>
          </div>
          <div className="chat-topbar-actions">
            {mobile && <Button
              aria-label="新建会话" title="新建会话"
              className="topbar-new-session" disabled={busy}
              icon={<PlusOutlined aria-hidden />}
              onClick={handleNewSession}
            />}
            <Button
              aria-label="使用说明" title="使用说明"
              className="topbar-help-button"
              icon={<QuestionCircleOutlined aria-hidden />}
              onClick={() => setHelpOpen(true)}
            >
              {mobile ? null : "使用说明"}
            </Button>
            <div className={`run-indicator ${session.isRunning ? "run-indicator--live" : ""}`}>
              {session.isRunning ? <BranchesOutlined aria-hidden /> : online ? <CheckCircleOutlined aria-hidden /> : <Spin size="small" />}
              {!online ? connectionLabel(session.connectionState) : session.isRunning ? "研搜中" : "已连接"}
            </div>
          </div>
        </header>

        {session.lastError ? (
          <Alert
            className="chat-alert"
            message={session.lastError}
            showIcon
            type="error"
          />
        ) : null}

        <section className="chat-stream-panel" ref={streamRef}>
          <ConversationThread turns={turns} allowKnowledge={role === "admin"} onPrompt={text => {
            setQuery(text);
            document.querySelector<HTMLTextAreaElement>(".composer-shell textarea")?.focus();
          }} />
        </section>

        <ChatComposer
          connected={online}
          isCancelling={session.isCancelling}
          isRunning={session.isRunning}
          isUploading={session.isUploading}
          onCancel={handleCancel}
          onQueryChange={setQuery}
          onStagedItemsChange={setStagedItems}
          onSubmit={handleSubmit}
          onUpload={handleUpload}
          query={query}
          stagedItems={stagedItems}
          uploadedItems={session.uploadedItems}
        />
      </main>

      <HelpPanel open={helpOpen} onClose={() => setHelpOpen(false)}
        canManage={role === "admin"} onManage={() => { setHelpOpen(false); setKbOpen(true); }}
        canInsert={!busy && !query.trim()}
        onInsert={text => {
          setQuery(text);
          setHelpOpen(false);
          document.querySelector<HTMLTextAreaElement>(".composer-shell textarea")?.focus();
        }} />

      {keysOpen && account && role === "admin" && <ModelKeys onClose={()=>setKeysOpen(false)}/>}
      <KnowledgeManager authEnabled={authEnabled} onClose={() => setKbOpen(false)} open={kbOpen} />

    </div>
  );
}
