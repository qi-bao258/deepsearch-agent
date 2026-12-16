/**
 * 账号历史由 MySQL 持久化，旧模式继续使用 localStorage。
 *
 * 每次提交任务时按 thread_id 记录一条；任务结束时回填状态与结果摘要。
 * 点击历史项可切回该会话（复用 thread_id：后端存活时 checkpointer 里
 * 还保留上下文，可直接继续追问）。
 *
 * 注意边界：后端任务注册表与 checkpointer 都在进程内存，重启后
 * 「继续追问」会退化为全新会话（历史条目仍可查看摘要），这是
 * InMemorySaver 的已知限制，持久化后端属于 P2 待办。
 */

import { accountApi } from "./api";
import { getStoredToken } from "./auth";
import { message } from "antd";

let remote: SessionHistoryEntry[] | undefined;
let writes=Promise.resolve();
export async function loadHistory(token:string,account:boolean){
  remote=account ? await accountApi<SessionHistoryEntry[]>("/history","GET",undefined,token) : undefined;
}
export function flushHistory(){return writes;}

const storageKey = () => "deepsearch.history." + sessionStorage.getItem("research_scope");
const MAX_ENTRIES = 50;
const RESULT_PREVIEW_CHARS = 8000;
/** 超过该时长仍处 running 状态的记录视为「已中断」（如页面刷新/后端重启） */
const STALE_RUNNING_MS = 10 * 60 * 1000;

export type SessionStatus = "running" | "success" | "failed" | "cancelled" | "interrupted";

export interface SessionHistoryEntry {
  favorite?: boolean;
  threadId: string;
  /** 会话标题：取最近一次提问 */
  query: string;
  updatedAt: string;
  status: SessionStatus;
  resultPreview: string;
  /** 会话产物目录，恢复会话时用于拉取文件列表 */
  sessionPath: string;
}

function readRaw(): SessionHistoryEntry[] {
  if(remote) return [...remote];
  try {
    const raw = window.localStorage.getItem(storageKey());
    if (!raw) {
      return [];
    }
    const parsed = JSON.parse(raw);
    return Array.isArray(parsed) ? (parsed as SessionHistoryEntry[]) : [];
  } catch {
    return [];
  }
}

function writeRaw(entries: SessionHistoryEntry[]): void {
  if(remote) {
    const token=getStoredToken();
    const before=remote;
    remote=entries.slice(0,MAX_ENTRIES);
    const changed=entries.find(e=>!before.includes(e));
    const removed=before.find(e=>!entries.some(row=>row.threadId===e.threadId));
    writes=writes.then(async()=>{
      if(changed) await accountApi("/history","PUT",changed,token);
      else if(removed) await accountApi("/history/"+removed.threadId,"DELETE",undefined,token);
    }).catch(()=>{message.error("历史记录同步失败，请刷新后核对");});
    return;
  }
  try {
    window.localStorage.setItem(storageKey(), JSON.stringify(entries.slice(0, MAX_ENTRIES)));
  } catch {
    console.warn("浏览器存储空间不足，无法保存本次会话");
  }
}

/** 读取历史（最新在前）；长时间停留在 running 的记录标记为已中断 */
export function listSessionHistory(): SessionHistoryEntry[] {
  const now = Date.now();
  return readRaw()
    .map((entry) =>
      entry.status === "running" &&
      now - new Date(entry.updatedAt).getTime() > STALE_RUNNING_MS
        ? { ...entry, status: "interrupted" as const }
        : entry
    )
    .sort((a, b) => Number(!!b.favorite) - Number(!!a.favorite) || b.updatedAt.localeCompare(a.updatedAt));
}

/** 任务启动 / 会话内再次提问：按 threadId 合并，置为 running */
export function recordSessionActivity(input: {
  threadId: string;
  query: string;
  sessionPath?: string;
}): void {
  const entries = readRaw();
  const now = new Date().toISOString();
  const index = entries.findIndex((entry) => entry.threadId === input.threadId);
  const existing = index >= 0 ? entries[index] : null;

  const next: SessionHistoryEntry = {
    threadId: input.threadId,
    favorite: existing?.favorite,
    query: input.query || existing?.query || "",
    updatedAt: now,
    status: "running",
    // 追问时清除上一轮答案，避免结果与当前问题错配。
    resultPreview: "",
    sessionPath: input.sessionPath || existing?.sessionPath || ""
  };

  if (index >= 0) {
    entries.splice(index, 1);
    entries.unshift(next);
  } else {
    entries.unshift(next);
  }
  writeRaw(entries);
}

/** 任务终态：回填状态、结果摘要与产物目录 */
export function markSessionFinished(input: {
  threadId: string;
  status: Exclude<SessionStatus, "running" | "interrupted">;
  result?: string;
  sessionPath?: string;
}): void {
  const entries = readRaw();
  const index = entries.findIndex((entry) => entry.threadId === input.threadId);
  if (index < 0) {
    return;
  }
  const entry = entries[index];
  entries[index] = {
    ...entry,
    updatedAt: new Date().toISOString(),
    status: input.status,
    resultPreview: input.result && input.result.length > RESULT_PREVIEW_CHARS
      ? input.result.slice(0, RESULT_PREVIEW_CHARS) + "\n\n（历史记录已截断）"
      : input.result || entry.resultPreview,
    sessionPath: input.sessionPath || entry.sessionPath
  };
  writeRaw(entries);
}

export function deleteSessionHistory(threadId: string): void {
  writeRaw(readRaw().filter((entry) => entry.threadId !== threadId));
}

export function toggleFavorite(id: string) {
  writeRaw(readRaw().map(e => e.threadId === id ? {...e, favorite: !e.favorite} : e));
}
