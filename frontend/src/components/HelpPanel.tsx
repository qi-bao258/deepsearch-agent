import {
  CloudServerOutlined,
  DatabaseOutlined,
  FileSearchOutlined,
  FileTextOutlined,
  PaperClipOutlined
} from "@ant-design/icons";
import { Drawer } from "antd";

interface HelpPanelProps {
  open: boolean;
  onClose: () => void;
}

const CAPABILITIES = [
  {
    icon: <CloudServerOutlined aria-hidden />,
    title: "网络搜索",
    desc: "接入 Tavily 抓取最新新闻、政策与行业资料，返回带来源链接的原始证据。"
  },
  {
    icon: <DatabaseOutlined aria-hidden />,
    title: "结构化查询",
    desc: "自动发现业务表与字段，执行 SQL 完成库存、销售、区域维度的聚合分析。"
  },
  {
    icon: <FileSearchOutlined aria-hidden />,
    title: "知识库问答",
    desc: "向量 + 关键词混合检索私有文档，返回带出处与页码的原文片段，结论可核对。"
  },
  {
    icon: <PaperClipOutlined aria-hidden />,
    title: "附件读取",
    desc: "解析 PDF、Word、Excel、Markdown 与纯文本，把你的材料纳入研究上下文。"
  },
  {
    icon: <FileTextOutlined aria-hidden />,
    title: "成果交付",
    desc: "多来源信息汇总为 Markdown 研报，并支持一键转换为 PDF 交付。"
  }
];

const STEPS = [
  "在底部输入框描述任务；如需参考本地资料，先点回形针上传附件。",
  "发送后执行轨迹实时回显在对话中——调用了哪个助手、查了什么、拿到了什么。",
  "任务完成后阅读结论与产物文件（消息下方出现），可继续追问深入细节。"
];

const OPERATIONS = [
  { key: "发送 / 换行", value: "Enter 发送任务，Shift + Enter 换行。" },
  { key: "取消任务", value: "研搜中点击右下角停止按钮发送取消请求，等待当前调用结束后收敛。" },
  { key: "新建会话", value: "桌面端用侧栏「新建研搜」，窄屏用顶栏「新建会话」。" },
  { key: "历史会话", value: "侧栏历史列表点击任意记录可切回该会话继续追问。" },
  { key: "连接状态", value: "侧栏顶部显示 WebSocket 连接情况，断开后自动重连。" }
];

export function HelpPanel({ open, onClose }: HelpPanelProps) {
  return (
    <Drawer
      className="help-drawer"
      onClose={onClose}
      open={open}
      placement="right"
      title="使用说明 · 深度研搜"
      width={520}
    >
      <div className="help-panel">
        <section className="help-section">
          <span className="help-kicker">用途</span>
          <p>
            深度研搜是一个对话式多智能体研究台：主智能体负责拆解你的问题，
            自动调度专业助手获取信息，并把结果汇总为带出处的研究结论。
            你只需要用自然语言提出任务，执行过程与产出文件都会实时回显在对话中。
          </p>
        </section>

        <section className="help-section">
          <span className="help-kicker">核心功能</span>
          <ul className="help-capability-list">
            {CAPABILITIES.map((item) => (
              <li key={item.title}>
                <span className="help-capability-icon">{item.icon}</span>
                <span className="help-capability-body">
                  <strong>{item.title}</strong>
                  <span>{item.desc}</span>
                </span>
              </li>
            ))}
          </ul>
        </section>

        <section className="help-section">
          <span className="help-kicker">使用步骤</span>
          <ol className="help-step-list">
            {STEPS.map((step, index) => (
              <li key={index}>
                <span className="help-step-index">{index + 1}</span>
                <span>{step}</span>
              </li>
            ))}
          </ol>
        </section>

        <section className="help-section">
          <span className="help-kicker">基本操作</span>
          <dl className="help-operation-list">
            {OPERATIONS.map((item) => (
              <div className="help-operation-item" key={item.key}>
                <dt>{item.key}</dt>
                <dd>{item.value}</dd>
              </div>
            ))}
          </dl>
        </section>
      </div>
    </Drawer>
  );
}
