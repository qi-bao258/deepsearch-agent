/**
 * 登录会话管理（前端访问控制的核心）
 *
 * 账号登录使用短期会话令牌，旧部署可继续配置静态令牌。
 * 会话保存在 sessionStorage——关闭浏览器标签即自动退出，避免公用电脑残留凭据。
 *
 * 职责：
 * - 凭据存取：getStoredToken / saveSession / clearSession
 * - 失效广播：HTTP 401 或 WS 1008 时通知订阅者弹出登录层
 * - 兼容既有部署：构建时注入的 VITE_API_TOKEN 作为默认凭据（免登录门直接通过）
 */

import { API_TOKEN } from "./config";

const SESSION_KEY = "deepsearch_auth_token";
const ROLE_KEY = "deepsearch_auth_role";

// 构建时注入的默认凭据：旧部署升级后行为不变（免手动登录）
const DEFAULT_TOKEN = API_TOKEN;

export interface AuthSession {
  token: string;
  role: string;
}

let expiryListener: (() => void) | null = null;
// 只有在"已登录"状态下发生的失效才广播——登录门里输错令牌的 401 不应触发
let sessionActive = false;

/** 订阅登录失效事件（返回取消订阅函数） */
export function onSessionExpired(listener: () => void): () => void {
  expiryListener = listener;
  return () => {
    if (expiryListener === listener) {
      expiryListener = null;
    }
  };
}

/** 会话失效广播：由 api 层的 401 拦截与 WS 1008 关闭触发 */
export function notifySessionExpired(): void {
  if (sessionActive) {
    sessionActive = false;
    expiryListener?.();
  }
}

/** 当前凭据：优先取本次登录会话，其次回落到构建时注入的默认凭据 */
export function getStoredToken(): string {
  return sessionStorage.getItem(SESSION_KEY) || DEFAULT_TOKEN;
}

/** 是否存在本次登录写入的会话（用于区分"手动登录"与"构建时默认凭据"） */
export function hasManualSession(): boolean {
  return Boolean(sessionStorage.getItem(SESSION_KEY));
}

export async function saveSession(token: string, role: string) {
  const bytes = new TextEncoder().encode(token);
  const hash = token && crypto.subtle
    ? Array.from(new Uint8Array(await crypto.subtle.digest("SHA-256", bytes))).join("-")
    : token ? createPrivateScope() : "local";
  sessionStorage.setItem("research_scope", hash);
  sessionStorage.setItem(SESSION_KEY, token);
  sessionStorage.setItem(ROLE_KEY, role);
  sessionActive = true;
}

export function getStoredRole(): string | null {
  return sessionStorage.getItem(ROLE_KEY);
}

export function clearSession(): void {
  sessionStorage.removeItem("research_scope");
  sessionStorage.removeItem(SESSION_KEY);
  sessionStorage.removeItem(ROLE_KEY);
  sessionActive = false;
}

function createPrivateScope() {
  return crypto.getRandomValues(new Uint32Array(4)).join("-");
}
