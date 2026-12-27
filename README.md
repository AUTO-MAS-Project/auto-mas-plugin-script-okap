<!-- auto-mas:i18n
{
  "display_name_i18n": {
    "zh_CN": "ok-ap \u4e13\u9879",
    "en": "ok-ap adapter",
    "ja": "ok-ap \u30a2\u30c0\u30d7\u30bf\u30fc"
  },
  "description_i18n": {
    "zh_CN": "\u5728 AUTO-MAS \u4e2d\u8c03\u5ea6 ok-ap \u7684\u84dd\u8272\u661f\u539f\uff1a\u65c5\u8c23\u65e5\u5e38\u4efb\u52a1\u3002",
    "en": "Schedule ok-ap's Azur Promilia daily routine from AUTO-MAS.",
    "ja": "AUTO-MAS \u304b\u3089 ok-ap \u306e\u65e5\u8ab2\u3092\u5b9f\u884c\u3057\u307e\u3059\u3002"
  },
  "tags_i18n": {
    "zh_CN": [
      "\u84dd\u8272\u661f\u539f\uff1a\u65c5\u8c23",
      "\u811a\u672c\u9002\u914d"
    ],
    "en": [
      "Azur Promilia",
      "Script adapter"
    ],
    "ja": [
      "\u30a2\u30ba\u30fc\u30eb\u30d7\u30ed\u30df\u30ea\u30a2",
      "\u30b9\u30af\u30ea\u30d7\u30c8"
    ]
  }
}
-->

<h1 align="center">AUTO-MAS · ok-ap 专项</h1>

<p align="center">手动或定时运行 ok-ap 的《蓝色星原：旅谣》一键日常。</p>

<p align="center">
  <a href="https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-okap/stargazers"><img alt="Stars" src="https://img.shields.io/github/stars/AUTO-MAS-Project/auto-mas-plugin-script-okap?style=flat-square"></a>
  <a href="https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-okap/forks"><img alt="Forks" src="https://img.shields.io/github/forks/AUTO-MAS-Project/auto-mas-plugin-script-okap?style=flat-square"></a>
  <a href="https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-okap/commits/main"><img alt="最近提交" src="https://img.shields.io/github/last-commit/AUTO-MAS-Project/auto-mas-plugin-script-okap?style=flat-square"></a>
  <a href="https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-okap/graphs/contributors"><img alt="贡献人数" src="https://img.shields.io/github/contributors/AUTO-MAS-Project/auto-mas-plugin-script-okap?style=flat-square"></a>
  <a href="https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-okap/actions/workflows/ci.yml"><img alt="CI" src="https://img.shields.io/github/actions/workflow/status/AUTO-MAS-Project/auto-mas-plugin-script-okap/ci.yml?style=flat-square"></a>
  <a href="https://pypi.org/project/auto-mas-okap-adapter/"><img alt="PyPI" src="https://img.shields.io/pypi/v/auto-mas-okap-adapter?style=flat-square"></a>
  <a href="https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-okap/blob/main/LICENSE"><img alt="许可证" src="https://img.shields.io/github/license/AUTO-MAS-Project/auto-mas-plugin-script-okap?style=flat-square"></a>
</p>

<!-- maintainers:start -->
**主要负责人**　[@beichen24a1](https://github.com/beichen24a1)
<!-- maintainers:end -->

## 功能介绍

先在 [ok-ap](https://github.com/longer-sausage/ok-ap) 中设置游戏账号、切换顺序和任务。AUTO-MAS 每次调度都会执行一轮完整的「一键日常」，并在运行历史中保存结果、重试记录和各项任务的详情。

## 首次使用

1. 在 ok-ap 配好游戏账号和「一键日常」，保持「生成汇总文件」开启，然后退出 ok-ap。
2. 在兼容的 AUTO-MAS 中安装并启用「ok-ap 专项」。
3. 进入「托管管理 → 新建托管」，选择 `ok-ap 专项`。宿主会自动创建首个 MAS 账号。打开托管设置，将「ok-ap 安装目录」设为包含 `data` 文件夹的外层目录，例如 `C:\Games\ok-ap`，然后保存。
4. 在托管卡片上手动运行首个账号，或把它加入调度队列。一次 MAS 账号运行就是一次完整的「一键日常」；实际游戏账号和切换顺序由 ok-ap 的「账号管理」控制。

同一个 ok-ap 安装只安排一个 MAS 调度入口，不要让多个 MAS 实例、桌面会话或手动打开的 ok-ap 同时使用。安装占用锁只覆盖同一个进程，不能作为跨进程互斥保证。

### 运行与报告

- 托管设置可填写用时上限、失败重试次数和账号每日运行上限。默认不重试；开启后每次重试都会重新跑整套一键日常。一次账号调度记一次，计数重启后保留，并按 MAS 的 UTC+4 日期更新。
- 账号页可以指定运行前、运行后脚本。它们会执行你选择的本机程序，只添加你信任的文件。失败会记入运行日志；停止任务时，尚未执行的后置脚本不会运行。
- MAS 历史保留运行结果、重试记录和原生日常子任务详情；通知跟随 MAS 的全局和账号设置，详情可选关闭、逐条或汇总。原生日志和汇总文件可在 ok-ap 工作目录的 `logs/ok-script.log`、`user_data/reports/` 查阅。
- 可在 Windows 主桌面运行。如果让 ok-ap 启动游戏，请以管理员身份运行 MAS。插件仅在 MAS 已提权且配置了安装目录时声明支持 Windows「桌面分身」（`child_session`），不支持切换到本机其他用户（`local_user`）。同一安装仍共用原生配置；切换运行位置前，先确认上一轮和原生窗口都已退出。

### 配置备份与问题包

- 托管编辑页的「配置恢复」管理 ok-ap 的 `configs/` 和 `user_data/configs/`。运行前会自动归档；恢复前会保存当前配置。恢复只影响这两棵目录：快照后新增的配置会移除，空目录也会还原。旧快照没有记录空目录，没留下任何文件记录的目录按不存在处理。同一安装共用备份。预览只显示文件名和大小，不读取或显示原生配置内容；备份在本机仍含原始数据，请勿共享。角色、战斗方案、路线等其他 `user_data/` 内容请用 ok-ap 自身的办法备份。
- 托管卡片的「更多」里可导出专项问题包。MAS 按宿主规则收集和脱敏主日志、近期轮转日志及失败历史，生成本机 ZIP。日常汇总文件和原生配置不包含在问题包里。发给别人前，建议先检查日志内容。
- 禁用插件或更换宿主前请备份 MAS 数据。重新启用兼容版本后，可恢复托管和账号记录。

### 失败回放

安装并启用 OBS 回放工具后，可在托管设置中开启失败回放。新托管默认关闭。桌面分身不会录制主桌面。

## 问题反馈

遇到问题或有功能建议，请前往 [AUTO-MAS 主仓 Issues](https://github.com/AUTO-MAS-Project/AUTO-MAS/issues) 反馈。

## 参与贡献

先阅读[插件开发与调试](https://doc.auto-mas.top/developer/plugins/fundamentals/develop.html)。插件源码位于 [src](https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-okap/tree/main/src)，SDK 和第三方依赖见 [pyproject.toml](https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-okap/blob/main/pyproject.toml)。历次更新见[更新日志](https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-okap/blob/main/CHANGELOG.md)。

<details>
<summary>开发、测试与发布说明</summary>

源码联调时将本仓库放在主仓的 `plugins/okap_adapter/`，重启后端后从插件中心启用。

插件使用宿主的声明式表单，不需要安装单独的前端。请使用配套开发宿主的测试依赖，另开干净目录，不要在日常使用的 MAS 安装上跑实验：

```powershell
$env:AUTO_MAS_HOST_SOURCE = 'C:\src\AUTO-MAS'  # 替换为上述提交的源码目录
python -m pytest -q
python -m build --wheel
```

`python -m build --wheel` 仅生成本地发行文件，不会发布或安装插件。测试与构建依赖请用开发环境准备。

</details>

## 关于

### 特别鸣谢

- 感谢 [ok-ap](https://github.com/longer-sausage/ok-ap) 开发者提供一键日常和运行汇总。

### 贡献者

感谢以下贡献者对本项目做出的贡献

<a href="https://github.com/AUTO-MAS-Project/auto-mas-plugin-script-okap/graphs/contributors">

  <img src="https://contrib.rocks/image?repo=AUTO-MAS-Project/auto-mas-plugin-script-okap" />

</a>

### Star History

[![仓库 Star 趋势](https://api.star-history.com/chart?repos=AUTO-MAS-Project/auto-mas-plugin-script-okap&type=date)](https://www.star-history.com/?repos=AUTO-MAS-Project/auto-mas-plugin-script-okap&type=date)

### 官方社区

欢迎加入 AUTO-MAS 项目组官方社群！

- QQ 交流群：[957750551](https://qm.qq.com/q/bd9fISNoME)
- QQ 开发者交流群：[1094208135](https://qm.qq.com/q/MJYbfjwScM)
- Telegram：[@AUTO_MAS_top](https://t.me/AUTO_MAS_top)
