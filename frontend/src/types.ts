export type ConnectionState = "connecting" | "connected" | "reconnecting" | "closed";

export type MonitorEventName =
  | "session_created"
  | "tool_start"
  | "assistant_call"
  | "task_started"
  | "task_result"
  | "task_finished"
  | "task_cancelled"
  | "error"
  | string;

/** task_finished 事件的终态：前端以它作为任务结束的唯一依据 */
export type TaskFinishStatus = "success" | "failed" | "cancelled" | "timeout" | string;

export interface MonitorMessage {
  type: "monitor_event";
  event: MonitorEventName;
  message: string;
  data: Record<string, unknown>;
  timestamp: string;
}

export interface PongMessage {
  type: "pong";
  message: string;
}

export type SocketMessage = MonitorMessage | PongMessage;

export interface TaskResponse {
  status: "started" | string;
  thread_id: string;
}

export interface CancelTaskResponse {
  status: "cancelled" | "cancelling" | string;
  thread_id: string;
  message?: string;
}

export interface UploadResponse {
  status: "uploaded" | string;
  files: string[];
}

export interface OutputFile {
  name: string;
  type: "file" | string;
  path: string;
  size: number;
  mtime: number;
}

export interface FileListResponse {
  files?: OutputFile[];
  error?: string;
}

export interface UploadedItem {
  uid: string;
  name: string;
  size: number;
  raw: File;
}

// ---------------------------------------------------------------------------
// 知识库管理（/api/kb/*）
// ---------------------------------------------------------------------------

export interface KbCategory {
  name: string;
  docs: number;
}

export interface KbCategoriesResponse {
  categories: KbCategory[];
}

export interface KbDocument {
  name: string;
  category: string;
  size: number;
  mtime: number;
  indexed: boolean;
}

export interface KbDocumentsResponse {
  write_enabled?: boolean;
  max_file_bytes?: number;
  documents: KbDocument[];
}

export interface KbRejection {
  name: string;
  reason: string;
}

export interface KbUploadResponse {
  accepted: string[];
  rejected: KbRejection[];
  rebuild_required: boolean;
}

export type KbRebuildStatusValue = "idle" | "building" | "success" | "failed" | string;

export interface KbRebuildStatus {
  status: KbRebuildStatusValue;
  progress: number;
  stage: string;
  docs: number;
  chunks: number;
  last_error: string;
  started_at: number;
  finished_at: number;
}

export interface KbRebuildResponse {
  status: "building" | string;
}

// ---------------------------------------------------------------------------
// 账号角色（RBAC）
// ---------------------------------------------------------------------------

export type AccountRole = "admin" | "assistant";

export interface AuthWhoamiResponse {
  role: AccountRole | string;
  auth_enabled: boolean;
  id?: number;
  username?: string;
}
