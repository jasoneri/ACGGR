
<!-- Release notes single source (zh_CN). Do NOT create docs/_github/release_notes*.md; keep versions and bullets 1:1 with docs/changelog_en.md (verified by res/i18n/build.py --check). -->

# 更新历史

[English](changelog_en.md) · **简体中文**

## `v0.1.2`

### 🍢 Feat/Fix

初始化可选择从 cgs 导入，包括配置，danbooru,kemono/pawchive,cbg 数据等

scriptWin 工具集抽离为可独立安装的 `acggr-py`（独立 `conf_dir`，入口 `acggr` / `acggr-cli --check`，内置 preview 通道应用内更新）。

+ 启动与界面
  + ✨ 新增交互式引导（Danbooru / Pawchive，设置界面可各自再次回放指引）
  + ✨ 新增快捷键速查面板（按 `?` 或 `Ctrl+/` 开关）；重构页内遮罩弹窗底座，修复原生句柄传染引发的浮窗无法点击问题
  + 启动屏升级为动态 SVG 动画
  + 启动与切页提速：裁剪冷启动导入链并懒加载配置与设置页签，后台预热 WebEngine 冷盘缓存；侧栏切换先出过渡占位再异步挂载，消除切页卡顿
  + Web / AriaNg 支持本地缓存秒开与后台静默刷新
  + 设置页查看器缩放上限提高到 100%；全局异步任务提示条改锚定右下角，不再遮挡右上角按钮组

+ danbooru
  + ✨ Tag 收藏支持分享与导入合并预览（支持分享码 / 文件导出导入及 Discord Webhook 推送）
  + ✨ 瀑布流分页栏升级为水平分隔条（支持悬浮微交互与折叠/展开该页卡片）
  + 不可预览隐藏
  + pin-tab : 右键 tab(tag-a) 可移到固定组，固定组在新进程或重启进入后自动加载
  + 优化大量图片时的渲染加载
  + 中键粘滞误关修复, viewer滑轮滚动修复仅图片区域能上下图切换
  + 卡片缩放档位再增两档

+ Viewer / 视频播放
  + Pawchive 与 Danbooru 统一接入本地流式分段代理，MP4/WEBM 边下边播体验对齐
  + 视频缓冲环改为严格三态（加载出现 / 持续转动 / 就绪消失），消除加载期抽搐重刷
  + 修复 Danbooru 视频预览偶发重复触发导致需关窗重开才能播放的问题

+ pawchive
  + ✨ 从 cgs 过渡新增的 YAML 全局过滤规则 说明面板，修改或排序后即时生效且保留已加载瀑布流缩略图
  + ✨ 帖子详情浮窗优化排版留白，并新增分页评论区（`Post` / `Comments` 切换按需加载）
  + 界面全面对齐 Fluent 风格（表格头像代理、三态分组勾选、详情预览与筛选面板等）
  + 右上「打开目录」随当前作者标签页目录联动打开，无作者页时回退默认保存目录
  + 卡片缩放档位再增两档；无服务端预览图的视频卡片显示播放占位图标与右下角 `▶ MP4` / `▶ WEBM` 标识
  + 批量下载按钮恢复双环进度指示
  + `pawchive.db` 接入 `pyapp-updater` 固定 Release 定时更新，客户端 7 天后台静默刷新

+ cbg
  + 油猴脚本升级至 v0.2：新增 `@noframes` 与常见验证码域名自动避让，调整默认浮层尺寸与层级

+ aira2监控
  + 下载历史记录

---

> [!Info] 下方记录会忽略修复动作相关的记录，含引导意义的条目除外

::: details v0.0.0
empty
:::
