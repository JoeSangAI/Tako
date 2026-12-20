<p align="center">
  <img src="docs/assets/icon.png" width="60" alt="Tako 图标：一团黑色的小章鱼">
</p>

<h1 align="center">Tako · 黏人智能体</h1>
<p align="center"><strong>你在哪个窗口做事，AI 就到哪个窗口帮忙。</strong><br>双击小章鱼，说「帮我回一下」。</p>
<p align="center"><a href="https://joesang.me/tako/#install"><strong>安装到 Mac →</strong></a>　 · 　<a href="https://joesang.me/tako/">产品官网</a>　 · 　<a href="docs/CONFIG.md">使用指南</a></p>

[![播放 Tako 介绍片：黏在哪里，哪里就有了智能。](docs/assets/tako-film.jpg)](https://www.bilibili.com/video/BV1Ez4i6iE8H/)

<p align="center"><sub>Apple 芯片 · macOS 14+ · 开源内测 · 真实任务需连接自己的 AI</sub></p>

> 六组动图使用 Tako 0.3.21 的原生章鱼和交互面板。对话和结果为预写示例，外部窗口与操作由代码重现。

## 起草微信回复，填入聊天框

群里问几点开始、多少人参加。把小章鱼拖到微信旁，双击告诉它「周五两点，12 人，场地待定」。点「填入」，改好后由你发送。

![Tako 把时间、人数和场地整理成草稿，填回当前群的输入框，没有发送。](docs/assets/ui-reply.gif)

## 把资料做成一页 PPT，再拟好微信配文

把活动资料拖进 Tako，告诉它只留时间、人数和安排。打开生成的 PPT 看一眼，要发给群里的那句话也已经拟好了。制作文件需要相应工具。

![筹备资料变成一页客户访谈工作坊安排，右侧面板同时给出 PPTX 文件与待核对的配文。](docs/assets/ui-brief.gif)

## 读合同，找出关键条款

把合同交给 Tako，问「离活动还有 5 天，现在解约要赔多少钱？」它指出第 8 条，列出 8,000 元 × 20% = 1,600 元，还提醒你核对书面通知要求。

![虚构租赁合同第 8 条写明取消费率，第 9 条要求书面通知。右侧按示例计算违约金，实际以合同为准。](docs/assets/ui-contract.gif)

## 把表格里的信息填进网页

打开场地预约页，把活动表拖给 Tako。活动名、时间、人数、设备逐项填好，你核对后再提交。能否自动填写取决于网页和浏览器权限。

![表格中的春季工作坊、周五 14:00、12 人和投影仪分别填进预约网页，停在未提交状态。](docs/assets/ui-form.gif)

## 听英文课，整理中文笔记

把 Tako 拖到课程窗口，说「用中文记下重点」。英文课讲到怎么做访谈，笔记里就留下了两条提问技巧。需本机转写组件，转写文字交给模型整理。

![英文课从假设性问题讲到最近一次购买，Tako 整理出中文要点和带全文的笔记文件。](docs/assets/ui-lesson.gif)

## 回到指定群聊时提醒你

在工作坊群旁双击 Tako，说「下次打开这个群，提醒我问场地和投影」。切去别的对话，再回到这个群，Tako 认出聊天标题后提醒你，不会替你在群里发言。

![离开春季工作坊群后切到团队周报，再回到工作坊群，Tako 显示场地和投影提醒，输入框保持空白。](docs/assets/ui-remind.gif)

## 安装与权限

[**安装 Tako →**](https://joesang.me/tako/#install)　Apple 尚未公证，请按[安装指南](docs/CONFIG.md#安装与连接)使用脚本。已有可用的 Codex、WorkBuddy、Qoder 或千问办公登录时优先复用，也可以连接自己的模型密钥。模型费用和额度由所选服务商决定。还没账号？[先看改写示例](docs/CONFIG.md#免账号看示例)。

**授权之前**　Tako 可以操作窗口、读本机文件和密钥配置、执行命令。任务所需的文字和截图可能发给你选的模型服务商。匿名使用统计默认开启，可关闭。请核对草稿和操作结果。

[隐私与权限](docs/PRIVACY.md) · [使用限制](docs/CONFIG.md#现在还做不到) · [章鱼的来历](https://joesang.me/writing/tako/) · [从源码构建](docs/BUILDING.md) · [更新日志](CHANGELOG.md)

<details>
<summary>影片与素材署名</summary>

品牌片为情境演绎。介绍片中的课程片段来自 Ali Ghodsi, [Deep Learning, Transformers, Fall 2023, Lecture 10](https://www.youtube.com/watch?v=JgWXZmQ0Q-0)，CC BY，已裁切重排。

</details>
