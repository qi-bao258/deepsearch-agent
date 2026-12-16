import { CompassOutlined, LockOutlined, UserOutlined } from "@ant-design/icons";
import { Alert, Button, Form, Input, Segmented } from "antd";
import { useEffect, useState } from "react";
import { accountApi } from "../lib/api";

export type LoginGateReason = "initial" | "expired" | "logged_out";

export function LoginGate({ reason, onLogin }: {
  reason: LoginGateReason;
  onLogin: (token: string) => Promise<void>;
}) {
  const [methods,setMethods]=useState({password:true,token:false});
  const [legacy,setLegacy]=useState(false);
  const [busy,setBusy]=useState(false);
  const [error,setError]=useState("");
  useEffect(()=>{
    accountApi<typeof methods>("/auth/methods").then(m=>{
      setMethods(m);
      setLegacy(!m.password && m.token);
    }).catch(()=>setError("无法连接账号服务，请确认后端已启动后刷新。"));
  },[]);
  async function submit(data:{username:string;password:string;token:string}) {
    setBusy(true);
    setError("");
    try {
      const token=legacy ? data.token.trim() : (await accountApi<{token:string}>("/auth/login","POST",data)).token;
      await onLogin(token);
    } catch(e) {
      setError(legacy ? "无法登录，请检查访问令牌与服务状态" : e instanceof Error ? e.message : "登录失败，请重试");
    } finally {setBusy(false);}
  }
  return <main className="login-gate account-gate">
    <section className="login-card" aria-label="登录">
      <div className="login-brand"><CompassOutlined />深度研搜</div>
      <h1 className="login-title">登录研究工作台</h1>
      <p className="login-subtitle">{reason==="expired"?"会话已失效，请重新登录。":reason==="logged_out"?"已退出登录。":"继续你的研究，查看历史与收藏。"}</p>
      {methods.password && methods.token && <Segmented block options={["账号密码","访问令牌"]} value={legacy?"访问令牌":"账号密码"} onChange={v=>{setLegacy(v==="访问令牌");setError("");}}/>}
      <Form key={String(legacy)} layout="vertical" requiredMark={false} size="large" onFinish={submit}>
        {!legacy && <Form.Item name="username" label="用户名" rules={[{required:true,whitespace:true,message:"请输入用户名"}]}>
          <Input prefix={<UserOutlined/>} placeholder="请输入用户名" autoComplete="username" maxLength={32} autoFocus/>
        </Form.Item>}
        <Form.Item name={legacy?"token":"password"} label={legacy?"访问令牌":"密码"} rules={[{required:true,message:legacy?"请输入访问令牌":"请输入密码"}]}>
          <Input.Password prefix={<LockOutlined/>} placeholder={legacy?"访问令牌":"请输入密码"} autoComplete="current-password" maxLength={legacy?512:128}/>
        </Form.Item>
        {error && <Alert showIcon type="error" message={error}/>}
        <Button className="login-submit" block type="primary" htmlType="submit" loading={busy}>登录</Button>
      </Form>
      <p className="login-hint">需要开通账号或重置密码？请联系管理员。</p>
    </section>
  </main>;
}
