import type { SelfCheckProgressItem } from '../types/ipc';

const names: Record<string, string> = {
  bootstrap_self_check: '准备自检',
  boss_proc: 'BOSS 客户端',
  boss_login: '账号登录',
  uia3: '读取工作台',
  screenshot: '简历画面',
  anomaly: '页面状态',
  secondary_display: '副屏准备',
  config: '智能服务',
  cloud_jobs: '云端岗位',
  boss_published_jobs: '本机岗位',
  monthly_data: '当月数据',
};

const busy: Record<string, string> = {
  bootstrap_self_check: '正在与 Python 托管内核建立命名管道连接…',
  boss_proc: '正在匹配 BOSS 主进程与窗口句柄…',
  boss_login: '正在识别登录窗口和工作台会话状态…',
  uia3: '正在遍历 Electron 窗口的 UIA3 控件树…',
  screenshot: '正在采集窗口画面并校验帧像素…',
  anomaly: '正在扫描验证弹窗和异常页面…',
  secondary_display: '正在枚举显示器并检查虚拟显示驱动…',
  config: '正在校验 AI 服务配置与知识库访问权限…',
  cloud_jobs: '正在请求云端岗位目录并解析岗位映射…',
  boss_published_jobs: '正在核对开放岗位数量与完整职位名称…',
  xiaoba: '正在校验企微账号绑定与小八单聊状态…',
};

const passed: Record<string, string> = {
  bootstrap_self_check: '桌面端自检模块已就绪',
  boss_proc: '已检测到 BOSS Electron 客户端进程',
  boss_login: '登录会话有效，已识别 BOSS 工作台',
  uia3: 'UIA3 已读取工作台文档节点',
  screenshot: '窗口截图已通过有效帧校验',
  anomaly: '异常监控已完成扫描，阻断告警 0 条',
  config: 'AI 或知识库服务配置已就绪',
};

// Only translate generic messages. Preserve measured results, live waits and specific errors.
const genericSuccess = new Set([
  '', '已就绪', '正常', '自检程序已就绪', 'BOSS 客户端已启动', 'BOSS 账号已登录',
  '页面内容读取正常', '简历画面读取正常', '页面状态正常', '云端服务已就绪',
]);

export function checkPresentation(item: SelfCheckProgressItem): SelfCheckProgressItem {
  const id = item.id || item.key;
  let detail = item.detail || '';
  if (item.status === 'running' && (!detail || detail === '检查中' ||
      /^正在(检查|启动自检|检测 BOSS 客户端|同步云端岗位|读取 BOSS 已上架)/.test(detail))) {
    detail = busy[id] ?? detail;
  } else if (item.status === 'passed') {
    if (id === 'secondary_display') {
      detail = detail === '副屏环境正常，切换副屏时将自动启用虚拟副屏'
        ? '虚拟显示器驱动 VDD 已就绪，按需启用'
        : detail.replace(/^副屏环境正常/, '副屏已准备就绪');
    } else if (genericSuccess.has(detail)) {
      detail = passed[id] ?? detail;
    }
  }
  return { ...item, title: names[id] ?? item.title, detail };
}

type ReminderStatus = {
  enabled: boolean;
  bound: boolean;
  online: boolean;
  reachable: boolean;
  last_failed?: boolean;
};

export function reminderCheck(data: ReminderStatus | null): SelfCheckProgressItem | null {
  if (!data?.enabled || ![data.bound, data.online, data.reachable].every(v => typeof v === 'boolean')) {
    return null;
  }
  const connected = data.bound && data.online && data.reachable;
  const detail = !data.bound ? '请在企微私聊小八发送“你好”，再联系管理员绑定该单聊。'
    : !data.online ? '已绑定企微，小八通知服务离线，请联系管理员。'
    : !data.reachable ? '企微已绑定，单聊通道不可达。请先给小八发一条消息。'
    : data.last_failed ? '单聊可用，上次提醒未确认送达，请核对企微。'
    : '小八服务在线，企微单聊通道可达';
  return {
    id: 'xiaoba', key: 'xiaoba', title: '企微提醒', label: '企微提醒',
    status: connected ? 'passed' : 'failed', detail,
  };
}
