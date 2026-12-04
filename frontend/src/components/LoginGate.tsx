import { LockOutlined } from "@ant-design/icons";
import { Alert, App as AntApp, Button, Form, Input } from "antd";
import { useState } from "react";

export type LoginGateReason = "initial" | "expired" | "logged_out";

interface LoginGateProps {
  /** 登录层可见性；应用主体保持挂载，仅被不透明层遮蔽 */
  open: boolean;
  /** 弹出原因：决定顶部提示文案（首次访问 / 登录失效 / 已退出） */
  reason: LoginGateReason;
  /** 校验并保存会话；失败时抛错，错误信息展示在表单上方 */
  onLogin: (token: string) => Promise<void>;
}

const REASON_NOTICES: Record<LoginGateReason, { type: "info" | "warning"; text: string }> = {
  initial: {
    type: "info",
    text: "本系统仅限授权人员使用，请输入管理员分配的访问令牌登录。"
  },
  expired: {
    type: "warning",
    text: "登录状态已失效（令牌被更换或会话过期），请重新登录继续操作。"
  },
  logged_out: {
    type: "info",
    text: "您已安全退出，如需继续使用请重新登录。"
  }
};

/**
 * 全屏登录门（访问控制入口）
 *
 * 设计要点：
 * - 不透明遮蔽：未登录状态下应用主体完全不可见、不可交互；
 * - 校验由父组件完成：本组件只收集令牌与展示错误；
 * - 登录成功后父组件关闭本层，原页面状态（草稿/历史/进行中任务）原样恢复。
 */
export function LoginGate({ open, reason, onLogin }: LoginGateProps) {
  const { message } = AntApp.useApp();
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");

  if (!open) {
    return null;
  }

  async function handleSubmit(token: string) {
    if (!token.trim()) {
      setError("请输入访问令牌");
      return;
    }
    setSubmitting(true);
    setError("");
    try {
      await onLogin(token.trim());
      message.success("登录成功");
    } catch (err) {
      if (err instanceof Error && err.name === "UnauthorizedError") {
        setError("访问令牌无效，请核对后重试（可向管理员获取）");
      } else {
        setError(err instanceof Error ? err.message : "登录失败，请稍后重试");
      }
    } finally {
      setSubmitting(false);
    }
  }

  const notice = REASON_NOTICES[reason];

  return (
    <div className="login-gate" role="dialog" aria-modal="true" aria-label="登录">
      <div className="login-card">
        <span className="panel-kicker">DEEPSEARCH</span>
        <h1 className="login-title">深度研搜</h1>
        <p className="login-subtitle">对话式多智能体研究台 · 请先登录</p>

        <Alert
          className="login-notice"
          type={notice.type}
          showIcon
          message={notice.text}
        />

        {error ? (
          <Alert className="login-notice" type="error" showIcon message={error} />
        ) : null}

        <Form onFinish={({ token }) => handleSubmit(token)}>
          <Form.Item
            name="token"
            rules={[{ required: true, message: "请输入访问令牌" }]}
          >
            <Input.Password
              className="login-token-input"
              prefix={<LockOutlined aria-hidden />}
              placeholder="访问令牌"
              autoComplete="current-password"
              autoFocus
            />
          </Form.Item>
          <Button
            className="login-submit"
            type="primary"
            htmlType="submit"
            block
            loading={submitting}
          >
            登录
          </Button>
        </Form>

        <p className="login-hint">
          访问令牌由系统管理员分配：管理员与助理账号权限不同，登录后自动识别。
        </p>
      </div>
    </div>
  );
}
