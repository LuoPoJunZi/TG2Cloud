# TG2Cloud v1.6.7 发布与兼容记录

## 发布状态

v1.6.7 待发布。辅助提交 A `8bc24fdd5d7cd1fe9100c3c8107fe03f3b26765e` 的五项 GitHub CI 已通过。入口提交 B、同标签原生双架构构建与公开下载核验待完成。

## 兼容与恢复

数据库沿用 schema 3，新增 v1.6.6 的 CloudDrive2 与 OpenList 可信升级基线。按原部署方式升级，事先备份配置、数据库、Bot 与个人监听 Session。回退时使用匹配的程序和升级前备份。失败保留默认手动清理，启用自动清理前请固定仍需重试的副本。已清理的本地文件无法通过恢复数据库找回。

## 发布资源

SHA256 当前未生成，不填写虚构摘要。

- TG2Cloud-v1.6.7-source.tar.gz
- SHA256SUMS.txt
- TG2Cloud-v1.6.7-compose-clouddrive2.tar.gz
- TG2Cloud-v1.6.7-compose-openlist.tar.gz
- COMPOSE-SHA256SUMS.txt

## 实机验收

真实用户 VPS 验收尚未执行。分别验证一键脚本和独立 Compose 的升级与重启恢复，检查真实 Telegram 手动转存、监听补拉、两网关 WebDAV 写入与云端文件。用可丢弃的测试副本核对定时清理、低空间提前清理、固定副本保护及清理记录。确认家庭成员的副本不受影响。
