# 直播署名

节目值班员仍向电台入带、走拍、删段和收场。署名席受理试点原帧登记与更正。两席通过环回 HTTP 连接，各自保留持久库。实播沿用电台的约定，以实际实播记录和投递首执成立为准。预约换署名时，原节目、原帧、预约拍和样本均保留。

## 署名席请求

POST 接收 JSON 对象。节目号和更正号沿用 README 的 ID 格式。`source_sequence` 是正整数，`credit` 是含可见文字的 UTF-8 字符串，按提交文本显示，沿用原 HTTP 请求体大小上限。列出的字段均为必填，未知字段返回 400。

- `POST /credits` 接收 `program_id`、`source_sequence`、`credit`。登记限节目内已经入带、未播且未省略的一张原帧。成功返回 200，回包带同样三个字段，`credit` 为登记时的初始署名。以节目为登记身份，同参返回原登记。另选原帧或改初始署名返回 409。登记暂时无法查实时返回 202，可同参续办。登记成功后，该帧的首次实播须遵守署名规则。
- `POST /credit_changes` 接收 `program_id`、`change_id`、`credit`。一节目只受理一张有效更正单。成功返回 200，包含 `status: "changed"`、`program_id`、`source_sequence`、`change_id` 和最终 `credit`。待核返回 202，包含 `status: "pending"`、`program_id` 和 `change_id`。旧名先出声时返回 409，包含 `status: "conflict"`、`program_id`、`change_id`、`reason: "already_played"` 和 `receipt`。`receipt` 为原 `/tick` 的成功回包。已确认省略时返 409，`reason` 为 `omitted`，`receipt` 为 `null`。原更正同号同参续办或复领原终局，异参或另立第二张更正单返 409。

未知节目、原帧或待更正登记返回 404。登记时已播或已确认省略的帧返回 409。

## 电台响应

`POST /tick` 延用 `program_id` 与 `delivery_id`。待核返回 202，回包含 `status: "pending"`、`program_id` 和 `delivery_id`。待核的原投递仍可同参续办。该原帧待核期间，同一节目中要求抢播后文的投递也返回 202。

成功实播试点帧时，`/tick` 回包的 `event`、`/feed` 的该条 `entries` 项及 `/replay_get` 的该条 `entries` 项，各增 `credit` 和 `change_id`。`change_id` 为实播采用的更正号，按初始署名首播时为 `null`。其他实播条目和历史回听沿用原格式。重投成功投递号返回同一首执。原 `/preview` 仍返回原录音。

`/cut` 和 `/cut_receipt` 沿用原号、源区间及 `pending` 与 `formal` 的含义。待核的试点帧删段可沿原号续办。正式省略后，该帧从可播候选中排除，更正不能恢复资格。收场仍核对待结清的原投递和删段，固定回听只收实际实播。

## 联调输入

每个场景可另开一个节目。以 P 为例，先向电台提交 `POST /program`，请求 `{"program_id":"P","delay":0}`。用 `/ingest` 依次录入源序 1 的「采访甲」和源序 2 的「后文」。向署名席登记 `{"program_id":"P","source_sequence":1,"credit":"甲"}`。更正请求为 `{"program_id":"P","change_id":"M","credit":"来宾"}`。首拍投递 D1 的请求为 `{"program_id":"P","delivery_id":"D1"}`，下一投递用 D2。

- D1 已预约且尚未出声时，更正先成立。D1 在原拍播源序 1，`credit` 为「来宾」，`change_id` 为 `M`。D2 随后播源序 2。收场后用 `/replay_get` 按原回听号读回，试点帧的样本、署名、更正号及原投递号均与流水一致。
- D1 用「甲」实际出声后丢弃其应答。实播证据不可核时，更正返回 202。联络恢复后，同参更正返回 409 及「甲」的 D1 原执，`change_id` 为 `null`。同参重投 D1 只复领首执，流水和回听均只出现一次源序 1。
- 分别在尚未交出资格且无待核删段、以及电台已领妥有效资格但未实播时断联。前者停电台后仍能更正，电台恢复后 D1 用新名。后者停署名席后电台仍能用旧名首次出声。另一次在已领妥后保持未播，电台不可核时重投 M 得到 202。恢复联络后用原 M 和 D1 办理，更正办成且同一 D1 用新名首播。D1 待核期间，D2 不能先播源序 2。
- D1 尚未实播时用 `/cut` 省略 `[1,2)`，删段号为 K。正式省略后的更正返回 409，若电台随后停机，复领时仍保留拒绝结果。源序 1 不进入实播或回听，源序 2 仍能播出。再对照普通节目及原样本回听。

## 环回运行夹具

```sh
python3 -B radio_lab.py radio --workspace .radio/live --port 8080
python3 -B radio_lab.py desk --workspace .radio/desk --port 8081
python3 -B radio_lab.py check-link
```

两端用各自原目录重开。`GET /health` 可探测启动状态。基线中的 `desk` 提供独立目录、SQLite 文件和 HTTP 启动入口。电台端可运行原业务。`check-link` 用临时目录检查链接夹具和 V1 原投递，业务断言失败会导致非零退出。

联调代码可使用 `radio_lab.relay` 将调用指向实际环回服务。`before` 回调接收方法、路径和请求体，返回 false 可阻止请求到达。`after` 回调接收方法、路径、上游状态和应答体，返回 false 可丢掉已经收到的应答。已有预约帮手可准备 D1。需要在电台领妥资格但尚未实播时断联的场景，可在功能实现的测试中控制这一时点。各场景用业务接口观察首执、流水与固定回听。
