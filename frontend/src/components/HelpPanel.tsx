import { ArrowRightOutlined, BookOutlined, QuestionCircleOutlined } from "@ant-design/icons";
import { Button, Drawer } from "antd";

interface HelpPanelProps {
  open: boolean;
  onClose: () => void;
  canManage: boolean;
  onManage: () => void;
  canInsert: boolean;
  onInsert: (text: string) => void;
}

const examples = [
  ["数据分析", "按销售数量列出前五种药品，注明统计时间和计算口径。"],
  ["网络搜索", "查找 Python 3.12 正式版的发布日期，附上官网链接。"],
  ["知识库", "从知识库提炼 2025 年第四季度货币政策要点，列出来源文件和 PDF 页码。"]
];

const questions = [
  ["怎样换行或停止任务？", "Enter 发送，Shift + Enter 换行。运行时点击输入框右下角的停止按钮，等待取消完成。"],
  ["如何修改密码或开通账号？", "使用用户名登录后，在侧栏底部打开「账号设置」或「用户管理」，选择「修改密码」。管理员可以新增用户、重置密码或停用账号。修改密码后需重新登录。"],
  ["怎样继续追问？", "在当前会话直接提问。切换会话时，从侧栏搜索历史问题，点击星标可置顶。手机上点击左上角菜单打开侧栏。"],
  ["能保存哪些内容？", "回答下方可复制正文或导出 Markdown。需要 PDF 时，在问题中明确要求生成 PDF，完成后从「输出文件」下载。历史中保留最近问题和回答预览，重要报告请及时下载。"],
  ["为什么找不到之前的上下文？", "服务重启后，历史预览仍可能保留，但模型的会话记忆会重置。请补充必要背景，再继续提问。"],
  ["无法发送怎么办？", "先查看右上角的连接状态。连接中断会自动重试。若长时间未连接，请检查后端服务和网络。上传附件时需等上传结束后再发送。"]
];

export function HelpPanel({ open, onClose, canManage, onManage, canInsert, onInsert }: HelpPanelProps) {
  return (
    <Drawer className="help-drawer" title={<><QuestionCircleOutlined /> 使用说明</>}
      onClose={onClose} open={open} width="min(100vw, 540px)" destroyOnHidden>
      <div className="help-panel">
        <section>
          <h3>开始一次研究</h3>
          <ol className="help-steps">
            <li>写明研究对象、时间范围和需要的结果。可用回形针添加当前会话的附件。</li>
            <li>点击发送，在「深度研搜过程」查看助手调度和工具调用。</li>
            <li>核对数据口径和原始来源，再追问或保存回答。</li>
          </ol>
        </section>
        <section>
          <h3>试用示例</h3>
          <p>{canInsert ? "选择示例填入输入框，编辑后再发送。" : "先完成当前任务或清空草稿，再填入示例。"}</p>
          {examples.slice(0, canManage ? 3 : 2).map(([label, text]) =>
            <button className="help-example" type="button" disabled={!canInsert} key={label} onClick={() => onInsert(text)}>
              <strong>{label}</strong><span>{text}</span><ArrowRightOutlined />
            </button>
          )}
        </section>
        {canManage && <section>
          <h3>附件与知识库有什么区别？</h3>
          <p>只在这次会话使用的资料，请从输入框上传。要在不同研究中重复使用，请在知识库选择文档和分类，点击入库，再重建索引。</p>
          <p>上传成功后查看「已入库文档」。若显示「待重建」，请等索引完成后再提问。扫描件需先识别文字。只读模式下请联系管理员开启写入权限。</p>
          <Button icon={<BookOutlined />} onClick={onManage}>打开知识库管理</Button>
        </section>}
        <section>
          <h3>常见问题</h3>
          {questions.map(([question, answer]) =>
            <details key={question}><summary>{question}</summary><p>{answer}</p></details>
          )}
        </section>
      </div>
    </Drawer>
  );
}
