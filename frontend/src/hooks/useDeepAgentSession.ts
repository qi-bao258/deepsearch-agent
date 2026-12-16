import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { getAuthWhoami,cancelTask, listSessionFiles, startTask, uploadSessionFiles } from "../lib/api";
import { markSessionFinished, recordSessionActivity } from "../lib/history";
import { getStoredToken, notifySessionExpired } from "../lib/auth";
import { WS_BASE_URL } from "../lib/config";
import { createThreadId, getStoredThreadId, storeThreadId } from "../lib/thread";
import type {
  ConnectionState,
  MonitorMessage,
  OutputFile,
  SocketMessage,
  UploadedItem
} from "../types";

const MAX_EVENTS = 120;

function extractString(data: Record<string, unknown>, key: string): string | null {
  const value = data[key];
  return typeof value === "string" ? value : null;
}

interface SessionOptions {
  /**
   * 会话是否启用（登录门控）：未登录时关闭 WS 连接，登录成功后自动建立。
   * 默认 true，保持旧调用方式兼容。
   */
  enabled?: boolean;
}

export function useDeepAgentSession(options?: SessionOptions) {
  const enabled = options?.enabled ?? true;
  const pendingHistory = useRef<string | null>(null);
  const socketRef = useRef<WebSocket | null>(null);
  const reconnectTimerRef = useRef<number | undefined>(undefined);
  const heartbeatTimerRef = useRef<number | undefined>(undefined);
  const uploadedNameSetRef = useRef<Set<string>>(new Set());
  // onmessage 闭包里拿不到最新 state，用 ref 供终态写入历史时读取产物目录
  const sessionPathRef = useRef("");
  const [threadId, setThreadId] = useState(getStoredThreadId);
  const [connectionState, setConnectionState] = useState<ConnectionState>("connecting");
  const [events, setEvents] = useState<MonitorMessage[]>([]);
  const [files, setFiles] = useState<OutputFile[]>([]);
  const [sessionPath, setSessionPath] = useState("");
  const [historyVersion, setHistoryVersion] = useState(0);
  const [result, setResult] = useState("");
  const [lastError, setLastError] = useState("");
  const [lastPongAt, setLastPongAt] = useState("");
  const [isRunning, setIsRunning] = useState(false);
  const [isCancelling, setIsCancelling] = useState(false);
  const [isUploading, setIsUploading] = useState(false);
  const [uploadedItems, setUploadedItems] = useState<UploadedItem[]>([]);

  const clearSocketTimers = useCallback(() => {
    if (reconnectTimerRef.current) {
      window.clearTimeout(reconnectTimerRef.current);
      reconnectTimerRef.current = undefined;
    }
    if (heartbeatTimerRef.current) {
      window.clearInterval(heartbeatTimerRef.current);
      heartbeatTimerRef.current = undefined;
    }
  }, []);

  const resetSession = useCallback(() => {
    const nextThreadId = createThreadId();
    storeThreadId(nextThreadId);
    if (socketRef.current) socketRef.current.onmessage = null;
    setConnectionState("connecting");
    setThreadId(nextThreadId);
    setEvents([]);
    setFiles([]);
    setSessionPath("");
    sessionPathRef.current = "";
    setResult("");
    setLastError("");
    setUploadedItems([]);
    uploadedNameSetRef.current.clear();
    setIsRunning(false);
    setIsCancelling(false);
  }, []);

  /** 从历史记录切回某个会话：复用 thread_id（后端存活时上下文还在） */
  const resumeThread = useCallback((nextThreadId: string, nextSessionPath = "", preview = "") => {
    storeThreadId(nextThreadId);
    if (nextThreadId !== threadId) {
      if (socketRef.current) socketRef.current.onmessage = null;
      setConnectionState("connecting");
    }
    setThreadId(nextThreadId);
    setEvents([]);
    setFiles([]);
    setSessionPath(nextSessionPath);
    sessionPathRef.current = nextSessionPath;
    uploadedNameSetRef.current.clear();
    setUploadedItems([]);
    setResult(preview);
    setLastError("");
    setIsRunning(false);
    setIsCancelling(false);
    setHistoryVersion((version) => version + 1);
  }, [threadId]);

  const refreshFiles = useCallback(async () => {
    if (!sessionPath) {
      return;
    }

    const response = await listSessionFiles(sessionPath);
    if (sessionPathRef.current !== sessionPath) return;
    if (response.error) {
      throw new Error(response.error);
    }
    setFiles(response.files || []);
  }, [sessionPath]);

  useEffect(() => {
    let disposed = false;

    // 未登录（登录门遮蔽中）不建立连接；登录成功后 enabled 翻转自动接入
    if (!enabled) {
      disposed = true;
      clearSocketTimers();
      socketRef.current?.close();
      socketRef.current = null;
      setConnectionState("closed");
      return () => undefined;
    }

    function connect() {
      clearSocketTimers();
      const hadSocket = Boolean(socketRef.current);
      socketRef.current?.close();
      setConnectionState(hadSocket ? "reconnecting" : "connecting");

      const token = getStoredToken();
      const encoded = btoa(String.fromCharCode(...new TextEncoder().encode(token)))
        .replaceAll("+", "-").replaceAll("/", "_").replace(/=+$/, "");
      const socket = new WebSocket(
        `${WS_BASE_URL}/ws/${encodeURIComponent(threadId)}`,
        token ? ["auth." + encoded, "deepsearch"] : ["deepsearch"]
      );
      socketRef.current = socket;

      socket.onopen = () => {
        if (disposed) {
          return;
        }
        setConnectionState("connected");
        setLastError("");
        heartbeatTimerRef.current = window.setInterval(() => {
          if (socket.readyState === WebSocket.OPEN) {
            socket.send("ping");
          }
        }, 25000);
      };

      socket.onmessage = (event) => {
        if (socketRef.current !== socket) {
          return;
        }
        try {
          const payload = JSON.parse(event.data) as SocketMessage;
          if (payload.type === "pong") {
            setLastPongAt(new Date().toISOString());
            return;
          }

          if (payload.type !== "monitor_event") {
            return;
          }

          if (pendingHistory.current !== null) {
            recordSessionActivity({threadId, query:pendingHistory.current,sessionPath:sessionPathRef.current});
            pendingHistory.current = null;
            setHistoryVersion(version=>version+1);
          }
          setEvents((previous) => [...previous, payload].slice(-MAX_EVENTS));

          if (payload.event === "session_created") {
            const path = extractString(payload.data, "path");
            if (path) {
              setSessionPath(path);
              sessionPathRef.current = path;
            }
          }

          if (payload.event === "task_result") {
            const finalResult = extractString(payload.data, "result");
            setResult(finalResult || payload.message);
          }

          // task_finished 是任务结束的唯一权威终态（后端保证必发）：
          // success / failed / cancelled / timeout 四种状态都会在这里收敛
          if (payload.event === "task_finished") {
            const status = extractString(payload.data, "status") || "failed";
            if (status === "success") {
              const finalResult = extractString(payload.data, "result");
              if (finalResult) {
                setResult(finalResult);
              }
            } else {
              const message = extractString(payload.data, "message") || `任务异常结束：${status}`;
              setLastError(message);
              setResult((previous) => previous || message);
            }
            setIsRunning(false);
            setIsCancelling(false);
            markSessionFinished({
              threadId,
              status: status === "success" ? "success" : status === "cancelled" ? "cancelled" : "failed",
              result: status === "success" ? extractString(payload.data, "result") || "" : undefined,
              sessionPath: sessionPathRef.current
            });
            setHistoryVersion((version) => version + 1);
          }

          if (payload.event === "task_cancelled") {
            setResult((previous) => previous || payload.message);
            setIsRunning(false);
            setIsCancelling(false);
            markSessionFinished({
              threadId,
              status: "cancelled",
              sessionPath: sessionPathRef.current
            });
            setHistoryVersion((version) => version + 1);
          }

          if (payload.event === "error") {
            setLastError(payload.message);
            setIsRunning(false);
            setIsCancelling(false);
            markSessionFinished({
              threadId,
              status: "failed",
              sessionPath: sessionPathRef.current
            });
            setHistoryVersion((version) => version + 1);
          }
        } catch (error) {
          setLastError(error instanceof Error ? error.message : "WebSocket 消息解析失败");
        }
      };

      socket.onerror = () => {
        if (!disposed && socketRef.current === socket) {
          setLastError("WebSocket 连接异常，请确认后端服务已启动");
        }
      };

      socket.onclose = (event) => {
        if (socketRef.current !== socket) {
          return;
        }
        clearSocketTimers();
        // 1008 = 鉴权失败：令牌被更换或已失效，立即广播登录失效并停止重连
        if (event.code === 1008) {
          if (!disposed) {
            setConnectionState("closed");
            notifySessionExpired();
          }
          return;
        }
        if (disposed) {
          setConnectionState("closed");
          return;
        }
        // 拒绝握手时浏览器只报告 1006，重新验证身份以免无限重连。
        if(event.code===1006) {
          void getAuthWhoami().catch(()=>{ /* HTTP 401 由 API 层触发退出 */ });
        }
        setConnectionState("reconnecting");
        reconnectTimerRef.current = window.setTimeout(connect, 2000);
      };
    }

    connect();

    return () => {
      disposed = true;
      clearSocketTimers();
      socketRef.current?.close();
    };
  }, [clearSocketTimers, enabled, threadId]);

  useEffect(() => {
    if (!sessionPath) {
      return;
    }

    refreshFiles().catch((error: unknown) => {
      setLastError(error instanceof Error ? error.message : "文件列表刷新失败");
    });

    if (!isRunning) return;
    const timer = window.setInterval(() => {
      refreshFiles().catch((error: unknown) => {
        setLastError(error instanceof Error ? error.message : "文件列表刷新失败");
      });
    }, 2500);

    return () => window.clearInterval(timer);
  }, [isRunning, refreshFiles, sessionPath]);

  const submitTask = useCallback(
    async (query: string) => {
      const cleanQuery = query.trim();
      if (!cleanQuery) {
        throw new Error("请输入研搜任务");
      }

      if (socketRef.current?.readyState !== WebSocket.OPEN) throw new Error("连接未就绪，请稍后重试");
      setIsRunning(true);
      setIsCancelling(false);
      setEvents([]);
      setResult("");
      setLastError("");
      try {
        pendingHistory.current = cleanQuery;
        const response = await startTask(cleanQuery, threadId);
        if (response.thread_id && response.thread_id !== threadId) {
          storeThreadId(response.thread_id);
          setThreadId(response.thread_id);
        }
        // 写入/刷新会话历史（effect 内 WS 终态回填状态与摘要）
        const activeThreadId = response.thread_id || threadId;
        if (pendingHistory.current !== null) recordSessionActivity({
          threadId: activeThreadId,
          query: cleanQuery,
          sessionPath: sessionPathRef.current
        });
        pendingHistory.current = null;
        setHistoryVersion((version) => version + 1);
        return response;
      } catch (error) {
        pendingHistory.current = null;
        setIsRunning(false);
        setIsCancelling(false);
        setResult(error instanceof Error ? error.message : "任务启动失败");
        throw error;
      }
    },
    [threadId]
  );

  const cancelCurrentTask = useCallback(async () => {
    if (!isRunning) {
      throw new Error("当前没有正在执行的任务");
    }

    setIsCancelling(true);
    setLastError("");
    try {
      const response = await cancelTask(threadId);
      if (response.status === "cancelled") {
        setIsRunning(false);
        setIsCancelling(false);
        setResult((previous) => previous || "任务已取消");
      }
      return response;
    } catch (error) {
      setIsCancelling(false);
      throw error;
    }
  }, [isRunning, threadId]);

  const uploadFiles = useCallback(
    async (items: UploadedItem[]) => {
      if (items.length === 0) {
        throw new Error("请选择要上传的文件");
      }

      const nextItems = items.filter((item) => !uploadedNameSetRef.current.has(item.name));

      if (nextItems.length !== items.length) {
        throw new Error("存在同名附件，请重命名后重新选择");
      }

      setIsUploading(true);
      setLastError("");
      try {
        const response = await uploadSessionFiles(
          nextItems.map((item) => item.raw),
          threadId
        );
        const accepted = nextItems.filter(item => response.files.includes(item.name));
        if (!accepted.length) throw new Error("没有文件上传成功，请检查文件名和格式");
        accepted.forEach(item=>uploadedNameSetRef.current.add(item.name));
        setUploadedItems((previous) => {
          const names = new Set(previous.map((item) => item.name));
          const next = [...previous];
          accepted.forEach((item) => {
            if (!names.has(item.name)) {
              names.add(item.name);

              next.push(item);
            }
          });
          return next;
        });
        return response;
      } finally {
        setIsUploading(false);
      }
    },
    [threadId]
  );

  const stats = useMemo(() => {
    const toolEvents = events.filter((event) => event.event === "tool_start").length;
    const assistantEvents = events.filter((event) => event.event === "assistant_call").length;
    const errorEvents = events.filter((event) => event.event === "error").length;

    return {
      toolEvents,
      assistantEvents,
      errorEvents,
      fileCount: files.length
    };
  }, [events, files.length]);

  return {
    connectionState,
    events,
    files,
    historyVersion,
    isCancelling,
    isRunning,
    isUploading,
    lastError,
    lastPongAt,
    refreshFiles,
    resetSession,
    resumeThread,
    result,
    sessionPath,
    stats,
    cancelCurrentTask,
    submitTask,
    threadId,
    uploadFiles,
    uploadedItems
  };
}
