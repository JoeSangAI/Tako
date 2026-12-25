<p align="center">
  <img src="docs/assets/icon.png" width="60" alt="Tako 图标：一团黑色的小章鱼">
</p>

<h1 align="center">Tako · 黏人智能体</h1>
<p align="center"><strong>你在哪个窗口做事，AI 就到哪个窗口帮忙。</strong><br>双击小章鱼，说「帮我回一下」。</p>
<p align="center"><a href="https://github.com/JoeSangAI/Tako/releases/latest/download/Tako.zip"><strong>下载 Mac 最新版（ZIP）</strong></a>　 · 　<a href="https://github.com/JoeSangAI/Tako/releases/tag/windows-preview-2026-12-25"><strong>下载 Windows 预览版</strong></a>　 · 　<a href="https://joesang.me/tako/#install">Mac 安装指南</a>　 · 　<a href="https://github.com/JoeSangAI/Tako/releases/latest">Mac 更新说明</a>　 · 　<a href="https://joesang.me/tako/">产品官网</a>　 · 　<a href="docs/CONFIG.md">使用指南</a></p>

[![播放 Tako 介绍片：黏在哪里，哪里就有了智能。](docs/assets/tako-film.jpg)](https://www.bilibili.com/video/BV1Ez4i6iE8H/)

<p align="center"><sub>Mac 版需 Apple 芯片和 macOS 14+ · Windows 11 预览版提供 x64 与 ARM64 包 · 开源内测 · 真实任务需连接自己的 AI</sub></p>

> 六组动图使用 Tako 0.3.21 的原生章鱼和交互面板。对话和结果为预写示例，外部窗口与操作由代码重现。

## 起草微信回复，填入聊天框

客户明早要过会，今晚就要设计和预算。把小章鱼拖到微信右边缘，等它黏住，双击交代：「六点前能给两版主视觉，预算没批，别承诺金额。」点「填入」，核对后再发。

![微信里客户临时催稿。Tako 拟好先交设计、待审批后再补预算的回复，填入输入框但不发送。](docs/assets/ui-reply.gif)

### 在桌面上继续改写

第一稿太正式？直接说「再短点，先说今天能给什么」。桌面面板提供「复制」，贴在微信窗口上时还可以用「填入」。

<p align="center"><img src="docs/assets/desktop-panel.png" width="520" alt="Tako 桌面面板：对同一条回复连续改写两次"></p>

## 把资料做成一页 PPT，再拟好微信配文

开渠道会前，群里有人问：「吃、穿、用，哪类网上零售额增长最快？」把统计局数据拖给 Tako，做一页对比图，再配一句能转发的结论。制作 PPT 需相应工具。

![2025 年 1—5 月，吃类网上零售额同比增长 14.5%，比实物商品网上零售额整体增速高 8.2 个百分点。](docs/assets/ui-brief.gif)

[下载这页可编辑的 PPTX](https://joesang.me/products/tako/retail.pptx) · [国家统计局数据原文](https://www.stats.gov.cn/xxgk/sjfb/zxfb2020/202506/t20250616_1960169.html)

## 读合同，找出关键条款

展厅费 8,000 元已经付清，离活动还剩 5 天。圈出取消条款，问「能退多少？发微信算通知吗？」按这份示例合同，可退 6,400 元，还要用签约邮箱通知。

![示例合同第 8 条约定扣 20%，第 9 条限定通知邮箱。Tako 给出扣款 1,600 元及退款 6,400 元的计算。](docs/assets/ui-contract.gif)

## 把表格里的信息填进网页

排期表里有三场会，两场在同一天。告诉 Tako「只约华东渠道复盘」。它把时段、14 人和设备需求填进预约页，提醒你确认无线麦。核对后再提交。

![从三行来访排期中选出 12 月 23 日 14:00–16:30 的华东渠道复盘。房间标有投影仪，未说明是否提供双无线麦。](docs/assets/ui-form.gif)

## 听英文课，整理中文笔记

听 Ali Ghodsi 讲 Transformer，没跟上最后一步。问 Tako：「8 个头拼起来，为什么还要乘一个矩阵？」中文笔记保留英文术语，方便回到原课核对。

![英文课原片与预写中文笔记同屏：每个头输出 m 维，8 个头拼成 8m 维，再通过可学习的输出投影映射回 m 维。](docs/assets/ui-lesson.gif)

听课需本机转写组件，文字交给所选模型整理。示例笔记依据 [Ali Ghodsi 的原课](https://www.youtube.com/watch?v=JgWXZmQ0Q-0&t=621s) 编写。

## 回到指定群聊时提醒你

包装马上要锁版，照片看不出两种银色的差别。告诉 Tako：「下次打开打样群，提醒我找印厂要两套实物样。」切回这个群时它才提醒你，不会往群里发消息。

![离开打样群去看团队周报，再回到指定群聊，Tako 伸出触手递来烫银和哑银的寄样提醒。](docs/assets/ui-remind.gif)

## 安装与权限

[**安装 Tako →**](https://joesang.me/tako/#install)　Apple 尚未公证，请按[安装指南](docs/CONFIG.md#安装与连接)使用脚本。首次打开会检查本机登录，推荐一个可用的 AI。可以选 ChatGPT、WorkBuddy、Qoder CN、[千问办公桌面版](docs/CONFIG.md#安装与连接)（仅面板文字），也可以用自己的密钥。切换失败会保留原设置。还没账号？[先看改写示例](docs/CONFIG.md#免账号看示例)。

**授权之前**　Tako 可以操作窗口、读本机文件和密钥配置、执行命令。任务所需的文字和截图可能发给你选的模型服务商。匿名使用统计默认开启，可关闭。请核对草稿和操作结果。

[隐私与权限](docs/PRIVACY.md) · [使用限制](docs/CONFIG.md#现在还做不到) · [章鱼的来历](https://joesang.me/writing/tako/) · [从源码构建](docs/BUILDING.md) · [更新日志](CHANGELOG.md)

<details>
<summary>影片与素材署名</summary>

品牌片为情境演绎。品牌片和听课演示中的原课节选来自 Ali Ghodsi, [Deep Learning, Transformers, Fall 2023, Lecture 10](https://www.youtube.com/watch?v=JgWXZmQ0Q-0)，[CC BY](https://creativecommons.org/licenses/by/3.0/)，已裁切重排。

</details>
