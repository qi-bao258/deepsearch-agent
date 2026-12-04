import {
  ApiOutlined,
  BookOutlined,
  BranchesOutlined,
  CheckCircleOutlined,
  LogoutOutlined,
  MessageOutlined,
  PlusOutlined,
  QuestionCircleOutlined
} from "@ant-design/icons";
import { Alert, App as AntApp, Button, Drawer, Empty, Spin } from "antd";
import { useEffect, useRef, useState } from "react";
import type { MouseEvent as ReactMouseEvent } from "react";
import { ChatComposer } from "./components/ChatComposer";
import { ConversationThread } from "./components/ConversationThread";
import type { ChatTurn } from "./components/ConversationThread";
import { HelpPanel } from "./components/HelpPanel";
import { KnowledgeManager } from "./components/KnowledgeManager";
import { LoginGate } from "./components/LoginGate";
import type { LoginGateReason } from "./components/LoginGate";
import { getAuthWhoami } from "./lib/api";
import {
  clearSession,
  getStoredToken,
  hasManualSession,
  onSessionExpired,
  saveSession
} from "./lib/auth";
import { deleteSessionHistory, listSessionHistory } from "./lib/history";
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
  const [query, setQuery] = useState("");
  const [stagedItems, setStagedItems] = useState<UploadedItem[]>([]);
  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const streamRef = useRef<HTMLElement | null>(null);

  // ---------------------------------------------------------------------------
  // 登录访问控制：checking（校验会话）→ authed（放行）/ guest（登录门遮蔽）
  // 应用主体始终挂载，登录门是不透明覆盖层——登录成功后草稿、历史、
  // 进行中任务等页面状态原样恢复，无需重建。
  // ---------------------------------------------------------------------------
  const [authState, setAuthState] = useState<"checking" | "authed" | "guest">("checking");
  const [gateReason, setGateReason] = useState<LoginGateReason>("initial");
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
        setRole(res.role === "assistant" ? "assistant" : "admin");
        // 免登录的默认凭据同样登记为会话，管理员更换 token 后 401 能触发登录门
        if (!hasManualSession()) {
          saveSession(getStoredToken(), res.role);
        }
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
        setGateReason("expired");
        setAuthState("guest");
      }),
    []
  );

  /** 登录门提交：校验候选令牌 → 保存会话 → 恢复原页面 */
  async function handleLogin(candidate: string) {
    const res = await getAuthWhoami(candidate);
    saveSession(candidate, res.role);
    setRole(res.role === "assistant" ? "assistant" : "admin");
    setAuthState("authed");
  }

  /** 退出登录：立即撤销访问权限并重置会话，避免下一位使用者看到本机数据 */
  function handleLogout() {
    clearSession();
    setGateReason("logged_out");
    setAuthState("guest");
    session.resetSession();
    setTurns([]);
    setStagedItems([]);
    setQuery("");
  }

  const [helpOpen, setHelpOpen] = useState(false);
  const [kbOpen, setKbOpen] = useState(false);
  const [history, setHistory] = useState<SessionHistoryEntry[]>(() => listSessionHistory());

  useEffect(() => {
    setHistory(listSessionHistory());
  }, [session.historyVersion]);

  /** 点击历史项：切回该会话，并把摘要恢复为一条已完成对话轮次 */
  function handleResume(entry: SessionHistoryEntry) {
    session.resumeThread(entry.threadId, entry.sessionPath);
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

  function handleDeleteHistory(event: ReactMouseEvent, threadId: string) {
    // 阻止冒泡：删除不应触发会话恢复
    event.stopPropagation();
    deleteSessionHistory(threadId);
    setHistory(listSessionHistory());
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
        result: session.result
      };

      return [...previous.slice(0, -1), nextLatestTurn];
    });
  }, [session.events, session.files, session.isRunning, session.result]);

  useEffect(() => {
    const streamNode = streamRef.current;
    if (!streamNode) {
      return;
    }

    window.requestAnimationFrame(() => {
      streamNode.scrollTo({
        top: streamNode.scrollHeight,
        behavior: "smooth"
      });
    });
  }, [turns]);

  async function handleSubmit() {
    const cleanQuery = query.trim();
    if (!cleanQuery) {
      message.warning("请输入研搜任务");
      return;
    }

    const nextTurn = createTurn(cleanQuery);
    setTurns((previous) => [...previous, nextTurn]);
    setQuery("");

    try {
      await session.submitTask(cleanQuery);
      message.success("任务已启动，执行过程会显示在对话中");
    } catch (error) {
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

  return (
    <div className="chat-app-shell min-h-dvh">
      <aside className="chat-sidebar" aria-label="会话信息">
        <div className="sidebar-brand">
          <span className="panel-kicker">DEEPSEARCH</span>
          <h1>深度研搜</h1>
          <p>对话式多智能体研究台</p>
        </div>

        <Button className="new-chat-button" block onClick={handleNewSession}>
          新建研搜
        </Button>

        {/* 知识库管理入口：仅管理员可见（助理账号后端亦 403 拦截） */}
        {role === "admin" ? (
          <Button className="kb-entry-button" block icon={<BookOutlined aria-hidden />} onClick={() => setKbOpen(true)}>
            知识库管理
          </Button>
        ) : null}

        <div className={`sidebar-status ${online ? "sidebar-status--online" : "sidebar-status--warn"}`}>
          <ApiOutlined aria-hidden />
          <span>连接状态</span>
          <strong>{connectionLabel(session.connectionState)}</strong>
        </div>

        <div className="sidebar-section sidebar-history">
          <span className="sidebar-label">历史会话</span>
          {history.length === 0 ? (
            <div className="session-history-empty">
              <Empty image={Empty.PRESENTED_IMAGE_SIMPLE} description="暂无会话记录" />
            </div>
          ) : (
            <ul className="session-history-list">
              {history.map((entry) => {
                const active = entry.threadId === session.threadId;
                return (
                  <li key={entry.threadId}>
                    <button
                      type="button"
                      className={`session-history-item ${active ? "session-history-item--active" : ""}`}
                      title={entry.query}
                      onClick={() => handleResume(entry)}
                    >
                      <span className="session-history-icon">
                        <MessageOutlined aria-hidden />
                      </span>
                      <span className="session-history-body">
                        <span className="session-history-title">{entry.query || "（未记录提问）"}</span>
                        <span className={`session-history-meta session-history-meta--${entry.status}`}>
                          {formatHistoryTime(entry.updatedAt)} · {statusLabel(entry.status)}
                        </span>
                      </span>
                      <span
                        role="button"
                        tabIndex={-1}
                        className="session-history-delete"
                        title="删除该记录"
                        onClick={(event) => handleDeleteHistory(event, entry.threadId)}
                      >
                        ×
                      </span>
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </div>

        {/* 退出登录：立即撤销访问权限并回到登录门 */}
        <Button className="logout-button" block icon={<LogoutOutlined aria-hidden />} onClick={handleLogout}>
          退出登录
        </Button>
      </aside>

      <main className="chat-main">
        <header className="chat-topbar">
          <div>
            <span className="panel-kicker">CHAT WORKSPACE</span>
            <h2>深度研搜对话</h2>
          </div>
          <div className="chat-topbar-actions">
            {/* ≤980px 断点下侧栏隐藏，此处是唯一的新建会话入口（桌面端由侧栏「新建研搜」承担） */}
            <Button
              aria-label="新建会话"
              className="topbar-new-session"
              icon={<PlusOutlined aria-hidden />}
              onClick={handleNewSession}
            >
              新建会话
            </Button>
            <Button
              aria-label="使用说明"
              className="topbar-help-button"
              icon={<QuestionCircleOutlined aria-hidden />}
              onClick={() => setHelpOpen(true)}
            >
              使用说明
            </Button>
            <div className={`run-indicator ${session.isRunning ? "run-indicator--live" : ""}`}>
              {session.isRunning ? <BranchesOutlined aria-hidden /> : <CheckCircleOutlined aria-hidden />}
              {session.isRunning ? "研搜中" : "待命"}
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
          <ConversationThread turns={turns} />
        </section>

        <ChatComposer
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

      <HelpPanel onClose={() => setHelpOpen(false)} open={helpOpen} />

      <KnowledgeManager onClose={() => setKbOpen(false)} open={kbOpen} />

      {/* 登录门：guest 时全屏遮蔽（首次访问 / 登录失效 / 已退出三种提示） */}
      {authState === "guest" ? (
        <LoginGate open reason={gateReason} onLogin={handleLogin} />
      ) : null}
    </div>
  );
}
