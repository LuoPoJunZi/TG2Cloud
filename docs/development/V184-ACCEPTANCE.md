# v1.8.4 发布与兼容记录

本版修复 TG2Cloud Media 子安装器在公开脚本或一次性外层会话中读取 EOF 的问题。沿用 CloudDrive2/OpenList schema 3，既有部署、转存、监听、队列、失败保留和回退路径保持独立。

## 本版改动

- Media 控制台新增统一交互输入入口。标准输入不是终端时从控制终端 `/dev/tty` 读取，避免把安装脚本文件流当作用户输入。
- Media 安装、升级、卸载、HTTPS、Telegram 监听登录和服务确认复用同一输入边界。
- 普通终端和测试通过替换 `builtins.input` 注入答案的路径保持兼容。

## 本地验证

- Media 生命周期回归 31/31 通过，新增脚本 stdin 到控制 TTY 回归通过。
- 修复文件 Python 语法检查和 `git diff --check` 通过。
- Windows 全量检查需要 Linux、历史 Git 对象和完整 Bot 依赖。当前环境存在临时目录权限、Git 配置注入、历史对象读取和 Telethon 缺失，相关失败不归因于本版交互修复。

## 发布状态

当前为待发布候选。正式 Release、同标签原生双架构 CI、Compose 资产、真实用户 VPS、Telegram、网盘和公网服务人工验收尚未执行。当前未生成 `TG2Cloud-v1.8.4-source.tar.gz`、`TG2Cloud-v1.8.4-compose-clouddrive2.tar.gz`、`TG2Cloud-v1.8.4-compose-openlist.tar.gz` 或 Media v1.8.4 资产。这里不填写虚构 SHA256、镜像摘要或 Actions 编号，不填写虚构摘要，正式发布后再补充实际结果。

## 兼容边界

CloudDrive2 与 OpenList 继续使用原有容器名、网络名、数据目录、数据库、Bot Session 和 WebDAV 配置。Media 继续使用独立目录、服务、数据库和 Compose 项目。本版不执行 VPS 部署、云端删除或真实 Telegram/网盘转存。
