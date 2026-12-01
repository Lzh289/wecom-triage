# 企业微信未读概览 · wecom-triage

> 把企业微信里堆积的未读消息按「该先回谁」排好序，并**告诉你为什么**这么排。

一个只看不发的本地小程序：读取企业微信 PC 端的本地数据库，按你**自己定义的规则**
给未读消息打分，给你一份私聊 / 群聊分开的优先级概览。

**不上传、不调云端 API、不需要任何 API Key、不需要大模型。**

![未读概览](docs/screenshots/overview.png)

---

## 为什么做这个

企业微信的未读管理比个人微信更难：

- 群特别多，而且大多是通知群、课程群、部门群，真正需要你回的被埋在下面
- 「谁在等我」没有任何地方告诉你，只能自己一屏屏翻
- 「谁比较重要」这件事，**只有你自己知道**，任何模型都只能猜

所以这里做了一个取舍：**重要性不交给模型判断，交给你的规则。**

模型/程序输出的是「事实」（谁发的、是不是问句、晾了多久），
你配置的是「价值」（这个人值多少分、多久没回算拖延）。
分数怎么来的，每一条都能展开看到。

---

## 核心特点

| 特点 | 说明 |
|---|---|
| **只读** | 不发送消息、不操控界面、不抢焦点 |
| **纯本地** | 无任何出站网络请求；唯一「联网」是浏览器访问 `127.0.0.1` |
| **可解释** | 每条消息都给出理由链：`老板 base=95 +57 · 命中「急」+25 · 已逾期 +22` |
| **确定性** | 同样输入永远同样输出，所以改一下权重能立刻重算、立刻看到排序变化 |
| **零训练** | 没有参数需要学习，消息再少也能用 |
| **零依赖** | 只用 Python 标准库，`pip install` 都不需要 |

---

## 快速开始

前提：Windows + 企业微信 PC 端（已登录）+ Python 3.10+。

### 第一步：解密本地数据库

企业微信的库是 **wxSQLite3 AES-128** 加密的，我们**不自己实现解密**——
手写加密算法一旦差一个字节，产出的是「结构正确但内容乱码」的库，比报错危险得多。

用现成工具（[wechat-decrypt](https://atomgit.com/gcw_xlkU87N4/wechat-decrypt)）：

```bash
git clone https://atomgit.com/gcw_xlkU87N4/wechat-decrypt.git tools\wecom-decrypt
cd /d tools\wecom-decrypt
pip install pycryptodome

python find_wxwork_keys.py      # 需企业微信保持登录运行
python decrypt_wxwork_db.py     # 输出到 wxwork_decrypted/
```

> 实测：16/16 个库密钥全部提取成功，18 个库全部解密。

### 第二步：跑起来

**不需要装任何依赖**——本项目只用 Python 标准库，有 Python 3.10+ 就行。

```bat
python -m wecom_triage digest --db-dir tools\wecom-decrypt\wxwork_decrypted
```

或者双击 **`start.bat`** 打开面板（它会自动找 Python：优先本地 `.venv`，
其次 `py` 启动器，最后 PATH 里的 `python`）。

需要更新快照时用 **`refresh.bat`**：它会**先重新解密、再启动面板**。

首次也可以运行 `start.bat --db-dir tools\wecom-decrypt\wxwork_decrypted`。
成功采集后，程序会把数据源目录记在本地缓存中，下次启动自动复用。
目录优先级是：`--db-dir` → `WECOM_DB_DIR` 环境变量 → 缓存记住的目录 →
`WECOM_TOOL_DIR\wxwork_decrypted`（工具目录默认 `tools\wecom-decrypt`）→
当前目录的 `wxwork_decrypted` → 原始 WXWork 目录。

> 想用虚拟环境也可以（`python -m venv .venv`），脚本会自动优先使用它，
> 但对一个零依赖项目来说不是必需的。

环境里没有企业微信也能看效果：

```bat
.venv\Scripts\python.exe examples\make_demo_db.py demo.db
.venv\Scripts\python.exe -m wecom_triage serve --db demo.db --no-collect
```

---

## ⚠️ 最重要的一个限制：读到的是快照

「先解密再读取」意味着**你读到的不是实时数据**。解密之后收到的新消息，
在重新解密之前不会出现在面板上。

这是实测踩过的坑：解密于 18:01，消息来于 18:04，面板上什么都没有，看起来像坏了。

程序会对比企业微信原库的文件时间，落后超过 1 分钟就提醒你：

```
解密数据比企业微信原库落后约 3 分钟——期间的新消息不会出现。
        重新解密一次即可：python decrypt_wxwork_db.py
```

**想看实时数据就重跑一次解密**（密钥已缓存，几秒完成）。`refresh.bat` 已经把这个动作串进去了。

首页会持续显示上次采集时间、快照文件时间及采集/配置错误。
文件时间只是快照新鲜度的参考；面板里的「重新采集」读取已有副本，不会执行解密。

---

## 界面

启动时会有一段约 2 秒的开场动画——只有一行 *For better communication*，字母从左到右逐个浮现：

![开场动画](docs/screenshots/intro.png)

**第一次打开会先让你设置权重**——重要性是这个程序的核心规则，
不设置就只能给你一个黑盒排序。右边是拿你的真实未读消息实时算出来的效果。

![首次设置](docs/screenshots/setup.png)

- **私聊**回答「我欠了谁的回复」，**群聊**回答「哪几条值得打扰我」——两个不同的问题，所以分两栏
- 每条都能「看理由」，展开完整分数构成
- 顶栏「另有 N 条未显示」是诚实统计：读不到正文的、你本机忽略的都会算进去

### 在面板里读消息，企业微信那边仍然是未读

企业微信有个很烦的行为：**点开聊天框就算已读**。想认真看内容，就得先把红点弄掉。

这个项目的做法是：点卡片上的「看消息」，右侧抽屉里直接读完整消息——

![会话详情](docs/screenshots/drawer.png)

因为读的是**本地解密快照**、且全程只读，所以：

- 在企业微信里打开会话 → **才会**标记已读
- 在我们面板里读完 → **不会**影响企业微信的未读状态

抽屉顶部会写明这一点。想真正标记完成，还是回企业微信点开；这里只负责「先看清楚要不要回」。

---

## 工作原理

### 企业微信和微信不是一套东西

| | 个人微信 4.x | 企业微信 5.x |
|---|---|---|
| 加密 | SQLCipher 4（每库独立 key + PBKDF2） | **wxSQLite3 AES-128-CBC**（每库 16 字节 key，无 HMAC） |
| 数据位置 | `xwechat_files/<wxid>/db_storage` | `Documents\WXWork\<corpid>\Data` |
| 消息正文 | 明文或 zstd 压缩 | **protobuf 包装**（`content → f1 → f2 → f1` 才是文本） |

### 表结构（解密后实测）

```
session.db   conversation_table          会话列表（S:单聊 / R:群聊 / 其他是功能页）
session.db   unread_conversation_table   每个会话的未读数
message.db   message_table               所有消息（content 是 protobuf）
user.db      user_table                  成员（数字 id，用来解析单聊会话名）
```

几个实现细节：

1. **只取 `S:` 和 `R:` 两种前缀**。`MAIL`（邮箱）、`Y:`（待办）、`M:`（会议）等
   是功能标签页，当成聊天会被「私聊加成」顶上来，反而干扰排序。
2. **单聊会话名要反查**。企微的会话记录里只有对端的数字 id，名字要去 `user_table` 找。
3. **富文本要当文本用**。`content_type=2` 是带 HTML 的富文本，正文已经解析出来了，
   去标签后当普通文本参与打分（不处理的话实测会丢 500 多条）。
4. **先确定未读窗口，再评分**。保留图片、语音等消息的元数据和占位，
   避免把历史文本误算成未读。按时间、序号和消息 ID 稳定排序；系统通知不占聊天未读窗口。
5. **失败可以重试**。只有消息成功落库且覆盖未读窗口，才更新该会话的采集检查点。
   升级旧缓存后会自动重新采集一次，补全此前丢弃的消息元数据，无需删库。
6. **显示缺口**。「另有 N 条未显示」包含缓存会话中未获取、范围过滤、@我过滤和本机忽略的部分。
   该统计只覆盖缓存已知的会话，不代表企业微信所有账号或未扫描会话的总数。

### 打分构成

```
total = 身份分 × 0.6 + 内容分 + 上下文分 + 紧迫分 − 陈年降级   （再 clamp 到 0-100）

身份分   标签基准分（老板 95 / 家人 85 / 同事 55 …）
内容分   关键词提升与过滤（累加但有上限，防止营销号堆词冲榜）
上下文分 是否问句、私聊加成、连续未回、是否已回过
紧迫分   按「回复时限」的进度递增，逾期加速
陈年降级 超过 3 天没人看的消息按天扣分（封顶 32）
```

最后按阈值切成 **P0 立刻回 / P1 今天回 / P2 有空看 / P3 可忽略**。

---

## 配置

两种配置方式：

- **网页面板** → 右上角「设置」（推荐）
- **直接编辑** `triage.json`：首页轮询时自动加载（约 2.5 秒）；无效配置会提示错误并保留上次有效配置。

```jsonc
{
  "labels": {                    // 标签：基础分 + 回复时限
    "老板": { "base": 95, "sla_minutes": 15,  "notify": "always" },
    "家人": { "base": 85, "sla_minutes": 60,  "notify": "always" },
    "同事": { "base": 55, "sla_minutes": 480, "notify": "silent" },
    "通知群": { "base": 90, "sla_minutes": 60, "muted": true }
  },
  "assignments": { "R:12345678901234": "通知群" },   // 会话 id 或显示名 -> 标签
  "sensitivity": "balanced",                         // strict / balanced / loose
  "keywords": { "boost": [{ "w": "急", "d": 25 }], "suppress": [{ "w": "收到", "d": -20 }] },
  "quiet_hours": { "enabled": true, "from": "22:30", "to": "08:00", "except_labels": ["家人"] },
  "staleness": { "enabled": true, "days": 3, "penalty_per_day": 8, "max_penalty": 32 }
}
```

`config.example.json` 是完整的默认值。

新保存的配置使用 `version: 2`，其中 `labels` 表示完整标签集合，删除的默认标签不会恢复。
旧版或未声明版本的配置继续支持局部标签覆盖。删除/重命名标签时，设置页同步维护分配、
默认标签、标签映射和免打扰例外；未在表单展示的 `notify` 等字段会保留。
切换敏感度会应用对应预设；没有切换时保留手写的 `tiers`。直接编辑敏感度时，
删除 `tiers` 可启用预设，保留 `tiers` 则继续使用自定义阈值。

`scope.backfill_days` 限制新导入的历史上下文，以源会话中的最新时间为基准，
并受每次读取条数限制；未读消息无论多旧都保留，超过 300 条时会扩大读取窗口。
现有缓存历史不会自动删除。

HTTP 预览和保存共用配置规则：默认 `mode: "patch"` 保留未提交字段，
`assignments` / `tag_mapping` 提交时整体替换；设置页使用 `mode: "replace"` 提交完整配置。
变更接口要求同源 JSON 请求及 `/api/bootstrap` 返回的启动令牌（`X-Triage-Token` 请求头）。

---

## 命令行

```
python -m wecom_triage panel      一键启动（应用窗口 + 关窗即退出）
python -m wecom_triage serve      启动网页面板
python -m wecom_triage digest     采集 + 打印文本概览
python -m wecom_triage sessions   列出企业微信会话
python -m wecom_triage collect    只采集不打分
python -m wecom_triage init       生成默认配置
python -m wecom_triage handle X   本机忽略某个会话的当前未读
```

所有命令都支持 `--db-dir <解密后的目录>`。

---

## 已知限制

| 限制 | 说明 |
|---|---|
| **读到的是快照** | 解密之后的新消息看不到，需要重新解密（程序会提醒） |
| **必须先解密** | 本项目不解密，依赖现成工具；目录里是密文时会明确提示 |
| **企业微信升级可能失效** | 加密与表结构都可能变；届时需要更新解密工具 |
| **语音 / 图片读不到正文** | 保存类型、顺序等元数据，用占位显示；未知类型显示为「其他」，不做 OCR 或语音识别 |
| **部分文本解析不到正文** | 命令行会统计「没有可显示正文」的消息数；类型是文本但正文为空/解码失败的也会计入，并单独注明条数 |
| **@我采用昵称启发式** | 尚未解析真实提及/引用关系，「只保留 @我」不会识别引用回复 |
| **功能标签页被过滤** | 邮箱、待办、会议等不算聊天，不参与排序 |
| **仅 Windows** | 依赖企业微信 PC 端的本地库布局 |

---

## 目录结构

```
wecom_triage/
├── config.py      默认配置、深合并、校验、原子读写
├── source.py      企业微信数据源（找库、校验解密状态、查询会话与消息）
├── collector.py   增量采集、归一化、范围过滤
├── store.py       SQLite：会话、消息、本机忽略状态
├── scorer.py      打分引擎（纯函数，可解释，零网络）
├── pipeline.py    存储 → 打分 → 会话排序
├── digest.py      文本概览渲染
├── server.py      内置 HTTP（只用标准库，只绑 127.0.0.1）
├── panel.py       一键启动器（起服务 + 开应用窗口 + 关窗即退出）
└── web/           前端（原生 HTML/CSS/JS，无构建步骤）
tests/             仿真数据，不需要企业微信
examples/          离线演示与演示库生成
```

---

## 开发

```bat
:: 跑测试（不需要企业微信，也不需要解密工具，更不需要装依赖）
python -m unittest discover -s tests -v

:: 前端表单交互回归（开发时需要 Node.js 22，无 npm 依赖）
node tests/frontend_regressions.js

:: 生成演示数据看效果
python examples\make_demo_db.py demo.db
python examples\demo_pipeline.py
```

`scorer.py` 与 `pipeline.py` 都是纯函数；采集层用鸭子类型的数据源替身，
测试里灌的是仿真的 SQLite 表，所以 CI 上没有企业微信也能跑。

---

## 免责声明

- 本项目**只读取**你自己账号在本机的企业微信数据，**不发送任何消息**。
- 读取企业微信本地数据库、从进程内存提取密钥属于逆向工程手段，
  **可能违反企业微信服务协议**，存在账号风险。请自行评估，仅用于个人、本机、自用。
- 如果用途涉及公司或团队，应当使用官方的「会话内容存档」接口
  （需要企业管理员开通并购买许可，且有员工知情同意要求）。
- 使用本软件产生的任何后果由使用者自行承担。

## 许可证

[MIT](LICENSE)
