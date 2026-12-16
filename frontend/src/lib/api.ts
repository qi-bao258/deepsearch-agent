import { message } from "antd";
import { API_BASE_URL } from "./config";
import { getStoredToken, notifySessionExpired } from "./auth";
import type {
  AuthWhoamiResponse,
  CancelTaskResponse,
  FileListResponse,
  KbCategoriesResponse,
  KbDocumentsResponse,
  KbRebuildResponse,
  KbRebuildStatus,
  KbUploadResponse,
  TaskResponse,
  UploadResponse
} from "../types";

function apiUrl(path: string): string {
  return `${API_BASE_URL}${path}`;
}

/** 401 未授权：触发全局登录失效流程（弹出登录层） */
export class UnauthorizedError extends Error {
  constructor(message: string) {
    super(message);
    this.name = "UnauthorizedError";
  }
}

interface RequestOptions {
  /** 显式指定凭据：登录门校验候选令牌时使用，绕开会话存储 */
  tokenOverride?: string;
}

async function requestJson<T>(input: RequestInfo | URL, init?: RequestInit, options?: RequestOptions): Promise<T> {
  // 后端启用 APP_AUTH_TOKEN / ADMIN_TOKEN 时所有 /api 请求都需要 Bearer 头；
  // 凭据优先级：显式 override（登录校验）> 会话存储 > 构建时默认值
  const headers = new Headers(init?.headers);
  const token = options?.tokenOverride ?? getStoredToken();
  if (token) {
    headers.set("Authorization", `Bearer ${token}`);
  }
  const response = await fetch(input, { ...init, headers });
  const contentType = response.headers.get("content-type") || "";
  const payload = contentType.includes("application/json")
    ? await response.json()
    : await response.text();

  if (!response.ok) {
    const message = Array.isArray(payload?.detail) ? "请检查输入格式与长度" :
      typeof payload === "object" && payload
        ? String((payload as Record<string, unknown>).detail ?? (payload as Record<string, unknown>).message ?? `HTTP ${response.status}`)
        : `HTTP ${response.status}`;

    // 凭据被管理员更换或已失效：立即广播，弹出登录层并保留当前页面状态
    if (response.status === 401) {
      if (token === getStoredToken() && options?.tokenOverride === undefined) notifySessionExpired();
      throw new UnauthorizedError(message);
    }

    const error = new Error(message) as Error & { status?: number };
    error.status = response.status;
    throw error;
  }

  return payload as T;
}

export async function startTask(query: string, threadId: string): Promise<TaskResponse> {
  return requestJson<TaskResponse>(apiUrl("/api/task"), {
    method: "POST",
    headers: {
      "Content-Type": "application/json"
    },
    body: JSON.stringify({
      query,
      thread_id: threadId
    })
  });
}

export async function cancelTask(threadId: string): Promise<CancelTaskResponse> {
  return requestJson<CancelTaskResponse>(apiUrl(`/api/task/${encodeURIComponent(threadId)}/cancel`), {
    method: "POST"
  });
}

export async function uploadSessionFiles(
  files: File[],
  threadId: string
): Promise<UploadResponse> {
  const formData = new FormData();
  formData.append("thread_id", threadId);
  files.forEach((file) => formData.append("files", file));

  return requestJson<UploadResponse>(apiUrl("/api/upload"), {
    method: "POST",
    body: formData
  });
}

export async function listSessionFiles(path: string): Promise<FileListResponse> {
  const url = new URL(apiUrl("/api/files"));
  url.searchParams.set("path", path);
  return requestJson<FileListResponse>(url);
}

export function getDownloadUrl(path: string): string {
  const url = new URL(apiUrl("/api/download"));
  url.searchParams.set("path", path);
  return url.toString();
}

// ---------------------------------------------------------------------------
// 账号角色（RBAC）
// ---------------------------------------------------------------------------

/**
 * 查询当前账号角色；传入 candidateToken 时校验候选凭据（登录门用）。
 * 401 时同样走全局失效广播——但登录前 sessionActive=false，不会误触失效流程。
 */
export async function getAuthWhoami(candidateToken?: string): Promise<AuthWhoamiResponse> {
  return requestJson<AuthWhoamiResponse>(
    apiUrl("/api/auth/whoami"),
    undefined,
    candidateToken ? { tokenOverride: candidateToken } : undefined
  );
}

// ---------------------------------------------------------------------------
// 知识库管理（/api/kb/*）
// ---------------------------------------------------------------------------

export async function listKbCategories(): Promise<KbCategoriesResponse> {
  return requestJson<KbCategoriesResponse>(apiUrl("/api/kb/categories"));
}

export async function listKbDocuments(): Promise<KbDocumentsResponse> {
  return requestJson<KbDocumentsResponse>(apiUrl("/api/kb/documents"));
}

export async function uploadKbDocuments(
  files: File[],
  category: string,
  overwrite: boolean
): Promise<KbUploadResponse> {
  const formData = new FormData();
  formData.append("category", category);
  formData.append("overwrite", overwrite ? "true" : "false");
  files.forEach((file) => formData.append("files", file));

  return requestJson<KbUploadResponse>(apiUrl("/api/kb/documents"), {
    method: "POST",
    body: formData
  });
}

export async function triggerKbRebuild(): Promise<KbRebuildResponse> {
  return requestJson<KbRebuildResponse>(apiUrl("/api/kb/rebuild"), {
    method: "POST"
  });
}

export async function getKbRebuildStatus(): Promise<KbRebuildStatus> {
  return requestJson<KbRebuildStatus>(apiUrl("/api/kb/rebuild/status"));
}

export function saveBlob(blob: Blob, name: string) {
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 30000);
}

export async function downloadFile(path: string, name: string) {
  try {
    const token = getStoredToken();
    const res = await fetch(getDownloadUrl(path), {
      headers: token ? { Authorization: "Bearer " + token } : {}
    });
    if (res.status === 401) notifySessionExpired();
    if (!res.ok || !res.headers.has("Content-Disposition"))
      throw new Error();
    saveBlob(await res.blob(), name);
  } catch {
    message.error("下载失败，请确认文件仍存在且账号有权访问");
  }
}

export function accountApi<T=unknown>(path:string, method="GET", body?:unknown, tokenOverride?:string) {
  return requestJson<T>(apiUrl("/api"+path),{
    method,
    headers:body ? {"Content-Type":"application/json"} : undefined,
    body:body ? JSON.stringify(body) : undefined
  },{tokenOverride});
}
