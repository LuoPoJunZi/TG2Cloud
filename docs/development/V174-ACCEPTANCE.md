# v1.7.4 发布与兼容记录

删除监听来源时可以保留任务或取消尚未开始的排队任务。新增已删除来源队列管理，减少来源失权和 Telegram 限流时的重复调度，改进 WebDAV 诊断、失败副本提示与 HTTPS 安装。

## 发布验证

提交 A 35ad73a5df4dd8c419a06ca6098282ebe8f6558b 通过 [repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50723709435)、[docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50723709438)、[website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50723709361)、[VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50723709451)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50723709538)。公网与内网安装脚本均固定到此提交。

本地全量 1,948 项，1,917 通过、31 条件跳过。修正更新日志索引后重新运行通过。网站 41 项、Ruff、编译、Bandit、ShellCheck 和安装清单检查通过。

提交 B aa4cf2f316fecc3028c52f4387c47896e9b7fc4b 通过 [docs-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50724362111)、[website-docs](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50724362177)、[tests](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50724362174)、[repository-quality](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50724362145)、[VPS installer checks](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50724362172)。

[同标签原生双架构检查与源码发布](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50724797798)和[镜像与部署包发布](https://github.com/LuoPoJunZi/TG2Cloud/actions/runs/50725306036)通过。已核对 Linux AMD64、ARM64 镜像版本与提交，两套部署包固定同一镜像 `ghcr.io/luopojunzi/tg2cloud@sha256:e7a966337d434a38565464036ecfff6f156043ee01941ac18a226c84b118280c`。发布源码和部署包逐文件比对通过。

## 资产 SHA256

- `COMPOSE-SHA256SUMS.txt` 3e5e479e9eb73f0e3e3dfbd3fb86715ae592980ac2b4831178e7d36634a23591
- `SHA256SUMS.txt` 5a72a3e3ee9e438d228062fa65349b39e5d01278a2d540ecb1e008a1580b3510
- `TG2Cloud-v1.7.4-compose-clouddrive2.tar.gz` d2f08734578bb624b9b641cab2c8a23c642a9f32e3c2063f69a52a79d819ca9a
- `TG2Cloud-v1.7.4-compose-openlist.tar.gz` 9b6da51d584f7a63f0f8e02efaf2a548a692630eafecb2bc0d515e9fff366b8f
- `TG2Cloud-v1.7.4-source.tar.gz` be5995cc04d16d50d2b06be48f0c827c320a0d24f88f7946521b974d0c65d6ec

## 兼容与验收

沿用 schema 3，新增 v1.7.3 双网关可信升级基线。按原部署方式升级，更新前备份配置、数据库、Session 和网关数据。回退需配套旧程序和备份。真实用户 VPS、Telegram 实号、ACME 与双网关上传尚未执行。
