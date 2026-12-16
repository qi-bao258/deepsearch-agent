import { useState } from "react";
import { UserOutlined } from "@ant-design/icons";
import { Alert, App, Button, Drawer, Form, Input, Modal, Popconfirm, Select, Spin } from "antd";
import { accountApi } from "../lib/api";
import type { AccountRole } from "../types";

interface User {id:number;username:string;role:AccountRole;active:number}
const label=(role:AccountRole)=>role==="admin"?"管理员":"普通用户";
const rules=[{required:true,min:12,message:"请设置至少 12 个字符的密码"}];

export function Accounts({id,username,role,signOut}:{id:number;username:string;role:AccountRole;signOut:()=>void}) {
  const {message}=App.useApp();
  const [open,setOpen]=useState(false);
  const [users,setUsers]=useState<User[]>([]);
  const [busy,setBusy]=useState(false);
  const [loading,setLoading]=useState(false);
  const [error,setError]=useState("");
  const [action,setAction]=useState<"create"|"change"|User>();
  const admin=role==="admin";
  async function refresh(){
    setLoading(true);
    setError("");
    try {setUsers(await accountApi<User[]>("/users"));}
    catch {setError("用户列表加载失败，请重试");}
    finally {setLoading(false);}
  }
  async function save(data:Record<string,unknown>,user?:User){
    setBusy(true);
    try {
      if(user) await accountApi("/users/"+user.id,"PATCH",data);
      else if(action==="change"){
        await accountApi("/auth/password","POST",data);
        signOut();
        return;
      } else await accountApi("/users","POST",data);
      setAction(undefined);
      message.success("账号已更新");
      await refresh();
    } catch(e){message.error(e instanceof Error?e.message:"保存失败");}
    finally {setBusy(false);}
  }

  return <>
    <Button block className="account-entry" icon={<UserOutlined/>} onClick={()=>{setOpen(true);if(admin)void refresh();}}>
      <span>{username}</span>{admin?"用户管理":"账号设置"}
    </Button>
    <Drawer title={admin?"用户管理":"账号设置"} width="min(100vw, 520px)" open={open} onClose={()=>setOpen(false)}>
      <div className="user-row"><div><strong>{username}</strong><small>{label(role)} · 当前账号</small></div>
        <Button onClick={()=>setAction("change")}>修改密码</Button></div>
      {admin && <>
        <div className="user-row"><strong>工作台成员</strong><Button type="primary" onClick={()=>setAction("create")}>新增用户</Button></div>
        {error && <Alert type="error" message={error} action={<Button onClick={refresh}>重试</Button>}/>}
        <Spin spinning={loading}>
          {users.map(u=><div className="user-row" key={u.id}>
            <div><strong>{u.username}</strong><small>{label(u.role)} · {u.active?"正常":"已停用"}</small></div>
            {id===u.id?"本人":<div className="user-actions">
              <Button onClick={()=>setAction(u)}>编辑</Button>
              <Popconfirm title={u.active?"停用账号并注销其会话？":"重新启用账号？"} onConfirm={()=>save({active:!u.active},u)}>
                <Button danger={!!u.active} disabled={busy}>{u.active?"停用":"启用"}</Button>
              </Popconfirm>
            </div>}
          </div>)}
        </Spin>
      </>}
    </Drawer>
    <Modal title={action==="change"?"修改密码":action==="create"?"新增用户":"编辑账号 · "+action?.username}
      open={!!action} onCancel={()=>setAction(undefined)} footer={null} destroyOnHidden>
      {action && <Form layout="vertical" requiredMark={false} initialValues={{role:typeof action==="object"?action.role:"assistant"}} onFinish={v=>save(v,typeof action==="object"?action:undefined)}>
        {action==="create" && <Form.Item label="用户名" name="username" rules={[{pattern:/^[a-zA-Z0-9][a-zA-Z0-9._-]{2,31}$/,required:true,message:"3–32 位，以字母或数字开头，可包含 . _ -"}]}><Input maxLength={32} autoComplete="off"/></Form.Item>}
        {action==="change"?<Form.Item label="当前密码" name="password" rules={[{required:true,message:"请输入当前密码"}]}><Input.Password autoComplete="current-password" maxLength={128}/></Form.Item>:
        <Form.Item label="角色" name="role"><Select options={["assistant","admin"].map(value=>({value,label:label(value as AccountRole)}))}/></Form.Item>}
        <Form.Item label={typeof action==="object"?"重置密码（留空不修改）":"新密码"} name={action==="change"?"new_password":"password"} normalize={v=>v||undefined} rules={typeof action==="object"?[{min:12,message:"至少 12 个字符"}]:rules}>
          <Input.Password autoComplete="new-password" maxLength={128} placeholder="至少 12 个字符"/>
        </Form.Item>
        {action!=="create" && <p>{action==="change"?"保存后所有设备需重新登录。":"保存会注销该用户的会话。更改角色后将使用新的工作空间，原历史和文件不再可见。"}</p>}
        <Button block loading={busy} type="primary" htmlType="submit">保存</Button>
      </Form>}
    </Modal>
  </>;
}
