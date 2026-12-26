export const workflowTime = (date: string) =>
  new Date(date).toLocaleString('zh-CN', { timeZone: 'Asia/Shanghai', hour12: false });
